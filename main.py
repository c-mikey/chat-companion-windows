# -*- coding: utf-8 -*-
"""父进程：只管界面、旁路收集与群聊降噪调度。截图 + OCR 在 app/worker.py 的子进程里跑。

队列里收新消息 →
① 若当前会话开启「同步」，全量旁路落盘至自定义/默认目录的 <会话名>.jsonl（供 MIBO 读取，绝不丢噪点）；
② 若未对该会话静音回复建议且冒出新的对方消息：
   - 群聊启用三道护栏：噪点过滤 → 0.55s 防抖合并 → 待发建议软刷新保护（不粗暴冲掉眼前合理文案）；
③ 方案 D 歌词条给出 3 条候选 → 点一下填入，发送永远手动，静默期零调用。
"""
import ctypes
import multiprocessing
import queue
import threading
import time
import traceback
from collections import deque

from PySide6.QtCore import QTimer

from app import chatapps, collector, host_selection, persona, settings, single_instance, update, window_track, worker
from app.fill import fill, fill_box
from app.i18n import T
from app.overlay import Overlay
from app.version import VERSION
from core import cli_agents
from core.draft import is_group_noise, merge_avoid_candidates, style_sample_count
from core.engine import analyze, analyze_moment

_GROUP_DEBOUNCE_SEC = 0.55
_BUSY_WATCHDOG_SEC = 65.0
_HOST_POLL_SEC = 0.15

# {会话名: {history, result, rev, target, senders}}
chats = {}
state = {
    "area": None,
    "busy": False,
    "busy_since": 0.0,
    "job_id": 0,
    "rerun": None,
    "retiring": None,  # 已被取代、等待网络收尾的任务 id，最多留一个
    "cancel": None,
    "active_title": None,
    "active_meta": None,
    "hwnd": None,
    "app": None,
    "scope": None,
    "binding": 0,
    "editor": None,
    "chat": "",
    "user_paused": False,
    "last_probe": 0.0,
    "moment": None,  # {"key", "box", "reply_to", "ocr_lines", "jpeg"}
    "debounce": {},  # {title: (due_monotonic, rev, frame_times)}
    "reply_times": None,
}
inbox = queue.SimpleQueue()
results = queue.SimpleQueue()
update_result = queue.Queue()
commands = generation = verified = None


def chat_of(title):
    return chats.setdefault(title, {"history": deque(maxlen=60), "result": None, "rev": 0,
                                    "target": None, "senders": [], "last_filled": None,
                                    "pending_refresh": False, "avoid": []})


def _clear_regen_state(chat):
    chat["pending_refresh"] = False
    chat["avoid"] = []


def target_of(title):
    chat = chat_of(title)
    if chat["target"] in chat["senders"]:
        return chat["target"]
    return chat["senders"][0] if chat["senders"] else None


def _check_editor(hwnd, key, title):
    editor = state["editor"]
    if (not editor or editor[0] != title or editor[1] != verified.value or not editor[1]
            or state["hwnd"] != hwnd or state["chat"] != title or state["app"] != key
            or key not in settings.enabled_apps() or not host_selection.belongs_to_app(hwnd, key)
            or settings.app_scope(key) != chatapps.split_title(title)[0]
            or not capture_on.is_set() or settings.is_chat_reply_muted(title)):
        raise RuntimeError("会话已改变，请等重新识别")
    rect = window_track.get_window_rect(hwnd)
    if not rect or (rect.height, rect.width) != editor[2]:
        raise RuntimeError("窗口尺寸已改变，请等重新识别")
    foreground = window_track.u32.GetForegroundWindow()
    if foreground != hwnd and foreground not in ov._own_hwnds():
        raise RuntimeError("目标窗口不在前台")


def fill_reply(text):
    if state["hwnd"] is None:
        raise RuntimeError(T("未找到聊天窗口，请确认已经打开"))
    cur_chat = ov.current_chat()
    if not cur_chat:
        raise RuntimeError("尚未识别到会话，请稍后再试")
    hwnd, key = state["hwnd"], state["app"]
    if key:
        if (cur_chat != state["chat"] or key not in settings.enabled_apps()
                or not host_selection.belongs_to_app(hwnd, key)
                or chatapps.split_title(cur_chat)[0] != settings.app_scope(key)):
            raise RuntimeError("聊天软件或会话已切换")
        front = window_track.u32.GetForegroundWindow()
        if front != hwnd and host_selection.foreground_is_chat(front):
            raise RuntimeError("请在当前聊天窗口选择建议")
    # 朋友圈模式：直接精准填入当前绿色评论文本框，绝不加 @ 前缀、绝不误触发送
    if cur_chat == "朋友圈" and state.get("moment") and state["moment"].get("box"):
        fill_box(state["hwnd"], state["moment"]["box"], text)
        return
    if state["area"] is None:
        raise RuntimeError(T("输入区域尚不可用，请确认聊天窗口可见（不要最小化）"))
    if settings.reply_target() and settings.at_prefix():
        target = target_of(cur_chat)
        if target:
            text = f"@{target} " + text
    if key in chatapps.DESKTOP_CHATS:
        def guard():
            _check_editor(hwnd, key, cur_chat)
        guard()
        fill(hwnd, state["area"], text, app_key=key, guard=guard)
    else:
        fill(hwnd, state["area"], text)
    chat_of(cur_chat)["last_filled"] = text


def spawn_worker():
    p = multiprocessing.Process(target=worker.follow_hosts,
                                args=(q, commands, capture_on, debug_on, generation, verified),
                                daemon=True)
    p.start()
    return p


def set_debug(on):
    global dbg
    if not on:
        debug_on.clear()
        if dbg is not None:
            dbg.hide()
        return
    if dbg is None:
        from app.debugwin import DebugWindow

        dbg = DebugWindow(on_close=on_debug_closed)
    dbg.show()
    debug_on.set()


def on_debug_closed():
    debug_on.clear()
    ov.set_debug_switch(False)
    settings.save(debug_view_on=False)


def on_language_changed():
    if dbg is not None:
        dbg.retranslate()


def on_toggle_capture(on):
    if not on:
        state["user_paused"] = True
        capture_on.clear()
        state["debounce"].clear()
        state["rerun"] = None
        if state["busy"]:
            state["cancel"].set()
        state["editor"] = None
        return
    state["user_paused"] = False
    capture_on.set()
    state["last_probe"] = 0
    _try_auto_attach()


def _bind_host(hwnd, key, scope=None):
    """切换时先废弃旧窗口的识别结果与输入坐标，保留各自的历史与已完成建议。"""
    global child
    if state["busy"]:
        state["cancel"].set()
    if state.get("moment"):
        mc = chat_of(settings.MOMENTS_TITLE)
        mc["rev"] += 1
        mc["result"] = None
        _clear_regen_state(mc)
    state["debounce"].clear()
    state.update(binding=state["binding"]+1, hwnd=hwnd, app=key, scope=scope, chat="", area=None,
                 editor=None, moment=None, rerun=None, reply_times=None)
    generation.value = state["binding"]
    verified.value = 0
    ov.set_busy(False)
    ov.set_chat("")
    ov.show_cached(None)
    ov.set_host_area(None)
    ov.set_host_hwnd(hwnd)
    if not hwnd:
        return
    if child is None:
        child = spawn_worker()
    commands.put((state["binding"], hwnd, key, scope))
    ov.set_capture(True)


def _try_auto_attach():
    if commands is None:
        return
    now = time.monotonic()
    if now - state["last_probe"] < _HOST_POLL_SEC:
        return
    state["last_probe"] = now
    enabled = settings.enabled_apps()
    if state["user_paused"]:
        if state["hwnd"] and state["app"] not in enabled:
            _bind_host(None, None)
        return
    selected = host_selection.select_host(enabled, state["hwnd"])
    target = (selected[0], selected[1].key) if selected else (None, None)
    scope = settings.app_scope(target[1]) if target[1] else None
    if target != (state["hwnd"], state["app"]) or scope != state["scope"]:
        _bind_host(*target, scope)


def on_toggle_reply_mute(title, muted):
    """按会话记住伴聊开/关：关闭时立刻作废待发防抖与在途请求并隐藏底部提示；开启时即时恢复或触发起草。"""
    if not title:
        return
    chat = chat_of(title)
    if muted:
        if title == state["active_title"]:
            state["cancel"].set()
        state["debounce"].pop(title, None)
        if state["rerun"] and state["rerun"][0] == title:
            state["rerun"] = None
        chat["rev"] += 1
        chat["result"] = None
        _clear_regen_state(chat)
        if title == ov.current_chat():
            ov.set_pending_refresh(False)
            ov.set_busy(False)
        return

    # 重新开启该会话伴聊：优先展示未过时的缓存建议；若当前在朋友圈且评论框正开着，立刻起草评论
    if title == "朋友圈" and state.get("moment") and capture_on.is_set():
        m = state["moment"]
        chat["rev"] += 1
        _clear_regen_state(chat)
        request_analysis("朋友圈", m)
        return
    if chat.get("result"):
        if title == ov.current_chat():
            ov.show(chat["result"])
        return
    msgs = list(chat["history"])
    if msgs and msgs[-1][0] == "her" and capture_on.is_set():
        chat["rev"] += 1
        _clear_regen_state(chat)
        request_analysis(title, msgs)


def on_name_corrected(old, new):
    """更名时保留当前上下文，撤销按旧名称或旧关系生成的建议。"""
    source = chats.pop(old, None)
    target = chats.get(new)
    if source or target:
        active = source if source and (state["chat"] == old or not target) else target
        active["rev"] = 1 + max(c["rev"] for c in (source, target) if c)
        active["result"] = None
        active["last_filled"] = None
        _clear_regen_state(active)
        chats[new] = active
    for name in (old, new):
        state["debounce"].pop(name, None)
    if state["rerun"] and state["rerun"][0] in (old, new):
        state["rerun"] = None
    if state["active_title"] in (old, new):
        state["cancel"].set()
    if state["chat"] == old:
        state["chat"] = new
        if state["editor"] and state["editor"][0] == old:
            state["editor"] = (new, *state["editor"][1:])


# 切换关系时按当前会话最新语境即时重算（仅当伴聊开启且有可回复内容）
def on_relationship_change(title, _rel):
    if not title or not capture_on.is_set() or settings.is_chat_reply_muted(title):
        return
    if title == "朋友圈":
        if state.get("moment"):
            mc = chat_of("朋友圈")
            mc["rev"] += 1
            _clear_regen_state(mc)
            request_analysis("朋友圈", state["moment"])
        return
    chat = chat_of(title)
    msgs = list(chat["history"])
    if not msgs or not any(m[0] == "her" for m in msgs):
        return
    # 仅在最后一条是对方消息，或界面正展示着旧建议时立刻按新关系刷新
    if msgs[-1][0] == "her" or ov.has_active_suggestions():
        chat["rev"] += 1
        _clear_regen_state(chat)
        request_analysis(title, msgs)


def _post(channel, msg):
    channel.put(msg)
    try:
        QTimer.singleShot(0, ov.app, pump)
    except (RuntimeError, TypeError):
        # 旧版 Qt 没有带上下文的重载。界面存活时 tick 仍会消费队列。
        pass


def relay_messages():
    """阻塞等待采集子进程。只在 Qt 主线程读写会话状态。"""
    while True:
        msg = q.get()
        if msg is None:
            return
        _post(inbox, msg)


def analyze_bg(msgs, title, revision, job_id, reply_to, cancel, avoid=()):
    def _on_partial(partial_r):
        _post(results, ("partial", partial_r, title, revision, job_id))

    use_cli = settings.connection_mode() == "cli"
    cli_id = settings.cli_agent() if use_cli else None
    try:
        res = analyze(
            msgs, settings.relationship_for(title), context=settings.context(),
            model=(settings.cli_model() if use_cli else settings.draft_model()) or None,
            provider=settings.draft_provider(), base_url=settings.draft_base_url() or None,
            reply_to=reply_to, style=settings.style(), thinking=settings.thinking(),
            jev_provider=settings.jev_provider(), jev_model=settings.jev_model() or None,
            extra_samples=persona.get_learned_samples(12, path=persona.path_for_chat(title)),
            persona_note=persona.build_prompt_block(path=persona.path_for_chat(title)),
            on_partial=_on_partial, cancelled=cancel.is_set, cli_agent=cli_id,
            codex_speed=settings.codex_speed() if cli_id == "codex" else "standard",
            use_jev=settings.use_jev() and settings.has_jev_key(),
            avoid=list(avoid) if avoid else None,
        )
        _post(results, ("ok", res, title, revision, job_id))
    except Exception as e:
        _post(results, ("err", f"{T('分析失败: ')}{e}", title, revision, job_id))


def analyze_moment_bg(moment_info, revision, job_id, cancel=None, avoid=()):
    use_cli = settings.connection_mode() == "cli"
    cli_id = settings.cli_agent() if use_cli else None
    # Antigravity 的流式输入仅接受文本，保留用户在其他模型上的看图偏好。
    img = moment_info.get("jpeg") if settings.moments_vision() else None
    try:
        res = analyze_moment(
            moment_info.get("ocr_lines") or [],
            image_bytes=img,
            reply_to=moment_info.get("reply_to"),
            relationship=settings.relationship_for("朋友圈"),
            model=(settings.cli_model() if use_cli else settings.draft_model()) or None,
            provider=settings.draft_provider(),
            base_url=settings.draft_base_url() or None,
            style=settings.style(),
            thinking=settings.thinking(),
            extra_samples=persona.get_learned_samples(12),
            persona_note=persona.build_prompt_block(),
            cli_agent=cli_id,
            codex_speed=settings.codex_speed() if cli_id == "codex" else "standard",
            avoid=list(avoid) if avoid else None,
            cancelled=cancel.is_set if cancel is not None else None,
        )
        _post(results, ("ok", res, "朋友圈", revision, job_id))
    except Exception as e:
        _post(results, ("err", f"评论生成失败: {e}", "朋友圈", revision, job_id))


def check_update_bg():
    r = update.check_latest(VERSION, repo=settings.update_repo())
    if r:
        update_result.put(r)


def request_analysis(title, payload, frame_times=None, *, avoid=(),
                     preserve_on_error=False, pending_on_error=False, loading_text=None):
    """优先起草新消息。最多两个在途任务，满时只保留最新一份完整上下文。"""
    if not capture_on.is_set() or settings.is_chat_reply_muted(title):
        return False
    state["debounce"].pop(title, None)
    if settings.connection_mode() == "cli":
        aid = settings.cli_agent() or cli_agents.find_best_ready_agent()
        if not aid:
            ov.set_status("未检测到可用 CLI Agent，请在设置页安装或切回 API Key", "warning")
            return False
        if not settings.cli_agent():
            settings.save(cli_agent_text=aid)
    else:
        if not settings.has_llm_key():
            ov.set_status(lambda name=settings.draft_provider_name():
                          f"{T('起草来源 ')}{name}{T(' 没填密钥，去设置里补上')}", "warning")
            return False
    avoid_list = list(avoid or ())
    if state["busy"] and state["retiring"] is not None:
        state["rerun"] = (
            title, payload, chat_of(title)["rev"], frame_times,
            avoid_list, bool(preserve_on_error), bool(pending_on_error), loading_text,
        )
        if title == state["active_title"]:
            state["cancel"].set()
        if title == ov.current_chat():
            if loading_text is None:
                ov.set_busy(True)
            else:
                ov.set_busy(True, loading_text)
        return True
    ov.set_pending_refresh(False)
    if state["busy"]:
        state["retiring"] = state["job_id"]
        state["cancel"].set()
    state["cancel"] = threading.Event()
    state["active_title"] = title
    state["job_id"] += 1
    job_id = state["job_id"]
    state["active_meta"] = {
        "job_id": job_id,
        "avoid": avoid_list,
        "preserve_on_error": bool(preserve_on_error),
        "pending_on_error": bool(pending_on_error),
        "loading_text": loading_text,
    }
    state["busy"] = True
    state["busy_since"] = time.monotonic()
    state["reply_times"] = (*frame_times, time.perf_counter()) if frame_times else None
    if title == ov.current_chat():
        if loading_text is None:
            ov.set_busy(True)
        else:
            ov.set_busy(True, loading_text)
    revision = chat_of(title)["rev"]
    if title == "朋友圈":
        target, args = analyze_moment_bg, (dict(payload), revision, job_id, state["cancel"], avoid_list)
    else:
        reply_to = target_of(title) if settings.reply_target() else None
        target, args = analyze_bg, (payload, title, revision, job_id, reply_to, state["cancel"], avoid_list)
    threading.Thread(target=target, args=args, daemon=True).start()
    return True


def _run_queued():
    pending, state["rerun"] = state["rerun"], None
    if pending:
        title, payload, revision, frame_times = pending[:4]
        avoid = pending[4] if len(pending) > 4 else ()
        preserve_on_error = pending[5] if len(pending) > 5 else False
        pending_on_error = pending[6] if len(pending) > 6 else False
        loading_text = pending[7] if len(pending) > 7 else None
        if title in chats and chats[title]["rev"] == revision:
            request_analysis(
                title, payload, frame_times,
                avoid=avoid,
                preserve_on_error=preserve_on_error,
                pending_on_error=pending_on_error,
                loading_text=loading_text,
            )


def on_manual_refresh(title):
    """用户主动点击「换一批」或群聊「新消息 · 刷新」时，立刻按当前会话/朋友圈上下文重算。"""
    if not title or not capture_on.is_set() or settings.is_chat_reply_muted(title):
        return
    chat = chat_of(title)
    pending_refresh = bool(chat.get("pending_refresh"))
    in_flight = state["busy"] and state["active_title"] == title
    queued = bool(state["rerun"] and state["rerun"][0] == title)
    if (in_flight or queued) and not pending_refresh:
        return
    if title == settings.MOMENTS_TITLE:
        moment = state.get("moment")
        if not moment:
            return
        cur_cands = list((chat.get("result") or {}).get("candidates") or [])
        avoid = merge_avoid_candidates(chat.get("avoid"), cur_cands)
        prev_rev = chat["rev"]
        chat["rev"] += 1
        started = request_analysis(
            title, dict(moment),
            avoid=avoid,
            preserve_on_error=True,
            pending_on_error=False,
            loading_text="正在换一批朋友圈评论…" if avoid else None,
        )
        if not started:
            chat["rev"] = prev_rev
        return

    msgs = list(chat["history"])
    if not any(m[0] == "her" for m in msgs):
        return
    if pending_refresh:
        avoid = []
        loading_text = "正在按最新群聊整理回复…"
    else:
        cur_cands = list((chat.get("result") or {}).get("candidates") or [])
        avoid = merge_avoid_candidates(chat.get("avoid"), cur_cands)
        loading_text = "正在换一批回复建议…" if avoid else None
    prev_rev = chat["rev"]
    prev_avoid = list(chat.get("avoid") or [])
    chat["pending_refresh"] = False
    if pending_refresh:
        chat["avoid"] = []
    chat["rev"] += 1
    started = request_analysis(
        title, msgs,
        avoid=avoid,
        preserve_on_error=True,
        pending_on_error=pending_refresh,
        loading_text=loading_text,
    )
    if not started:
        chat["rev"] = prev_rev
        chat["pending_refresh"] = pending_refresh
        chat["avoid"] = prev_avoid
        if pending_refresh and title == ov.current_chat():
            ov.set_pending_refresh(True)


def on_target_change(title, name):
    chat = chat_of(title)
    chat["target"] = name
    msgs = list(chat["history"])
    if not any(m[0] == "her" for m in msgs):
        return
    chat["rev"] += 1
    _clear_regen_state(chat)
    request_analysis(title, msgs)


def _flush_debounced():
    """检查群聊防抖合并窗是否到期，到期再发起分析。"""
    if not state["debounce"]:
        return
    now = time.monotonic()
    due_titles = [t for t, (due, _, _) in state["debounce"].items() if now >= due]
    for title in due_titles:
        _, rev, frame_times = state["debounce"].pop(title)
        chat = chat_of(title)
        if rev != chat["rev"] or settings.is_chat_reply_muted(title):
            continue
        msgs = list(chat["history"])
        if not msgs or msgs[-1][0] != "her":
            continue
        request_analysis(title, msgs, frame_times)


def _apply_timeline(title, chat, batch):
    """历史补录只更新记录与有序上下文。实时新增仍走原来的起草和学习流程。"""
    previous = chat.get("timeline", [])
    repeated = collector.collect_batch(title, batch, first=not previous)
    entries = batch.apply(previous)
    chat["timeline"] = entries
    ov.show_timeline(title, entries)
    live = [e for e in batch.live if e.uid not in repeated]
    live_ids = {e.uid for e in live}
    chat["history"].clear()
    chat["history"].extend((e.message[0], e.message[2], e.message[1]) for e in entries
                           if e.uid not in live_ids)
    chat["senders"] = list(dict.fromkeys(e.message[1] for e in reversed(entries)
                                       if e.message[0] == "her" and e.message[1]))
    return [e.message for e in live]


def drain():
    """把子进程队列里攒的东西全收掉。"""
    while True:
        try:
            msg = inbox.get_nowait()
        except queue.Empty:
            return
        if msg[0] == "host":
            _, source, msg = msg
            if source != state["binding"] or state["hwnd"] is None:
                continue
            if msg[0] != "dead" and (not capture_on.is_set() or state["app"] not in settings.enabled_apps()
                                     or state["scope"] != settings.app_scope(state["app"])):
                continue
        kind = msg[0]
        if kind == "editor":
            title = settings.resolve_title(msg[1])
            if title == state["chat"] and msg[2] == verified.value:
                state["editor"] = (title, msg[2], msg[3])
            continue
        if kind == "area":
            state["area"] = msg[1]
            state["editor"] = None
            ov.set_host_area(msg[1])
            continue
        if kind == "host_theme":
            ov.set_host_theme(msg[1])
            continue
        if kind == "chat":
            # 已排队的帧可能比用户刚保存的更正更早。
            title = settings.resolve_title(msg[1])
            state["editor"] = None
            settings.remember_chat_defaults(title)
            state["chat"] = title
            ov.set_chat(title)
            ov.set_sample_count(style_sample_count(list(chat_of(title)["history"])) if title else 0)
            if title and capture_on.is_set() and not settings.is_chat_reply_muted(title):
                cur_chat = chat_of(title)
                if (state["busy"] and state["active_title"] == title
                        and not (cur_chat.get("result") or {}).get("partial")):
                    meta = state.get("active_meta") or {}
                    loading_text = meta.get("loading_text")
                    if loading_text is None:
                        ov.set_busy(True)
                    else:
                        ov.set_busy(True, loading_text)
                elif cur_chat.get("pending_refresh") and ov.has_active_suggestions():
                    ov.set_pending_refresh(True)
            continue
        if kind == "debug":
            if dbg is not None:
                dbg.show_packet(msg[1])
            continue
        if kind == "status":
            ov.set_status(msg[1], "warning")
            ov.log(msg[1])
            continue
        if kind == "paused":
            ov.set_capture(False)
            continue
        if kind == "resumed":
            ov.set_capture(True)
            continue
        if kind == "dead":
            _bind_host(None, None)
            state["last_probe"] = time.monotonic() + 1.8
            ov.log(msg[1])
            continue
        if kind == "moment_box":
            if state.get("moment") is not None:
                state["moment"]["box"] = msg[1]
            continue
        if kind == "moment_close":
            if state["active_title"] == "朋友圈":
                state["cancel"].set()
            state["moment"] = None
            mc = chat_of("朋友圈")
            mc["rev"] += 1
            mc["result"] = None
            _clear_regen_state(mc)
            if state["rerun"] and state["rerun"][0] == "朋友圈":
                state["rerun"] = None
            if ov.current_chat() == "朋友圈":
                ov.show_cached(None)
                ov.set_busy(False)
            continue
        if kind == "moment_open":
            _, post_key, cbox, reply_to, ocr_lines, jpeg_bytes, area = msg
            state["area"] = area
            ov.set_host_area(area)
            state["moment"] = {
                "key": post_key,
                "box": cbox,
                "reply_to": reply_to,
                "ocr_lines": ocr_lines,
                "jpeg": jpeg_bytes,
            }
            mc = chat_of("朋友圈")
            mc["rev"] += 1
            mc["result"] = None
            _clear_regen_state(mc)
            if ov.current_chat() != "朋友圈":
                ov.set_chat("朋友圈")
            ov.invalidate_replies()
            if not settings.is_chat_reply_muted("朋友圈"):
                request_analysis("朋友圈", state["moment"])
            continue
        _, title, new, area = msg[:4]
        frame_times = msg[4] if len(msg) > 4 else None
        batch = msg[5] if len(msg) > 5 else None
        title = settings.conversation_name(title)
        if not title:
            continue
        if title != state["chat"]:
            settings.remember_chat_defaults(title)
        state["area"] = area
        ov.set_host_area(area)
        chat = chat_of(title)
        if batch is not None:
            new = _apply_timeline(title, chat, batch)
        replayed = 0 if batch is not None or chat["history"] else collector.replayed_count(title, new)
        for index, (who, name, text) in enumerate(new):
            # 记录用户人工回复前，取上一条对方消息与上次 AI 给出的候选，做实时对比学习
            if (index >= replayed and who == "me"
                    and (state["app"] not in chatapps.DESKTOP_CHATS or not settings.is_chat_reply_muted(title))):
                last_her = next((m[1] for m in reversed(chat["history"]) if m[0] == "her"), None)
                last_cands = (chat.get("result") or {}).get("candidates") or []
                learned = persona.record_human_reply(
                    title, text,
                    last_candidates=last_cands,
                    last_her_text=last_her,
                    last_filled_text=chat.get("last_filled"),
                    path=persona.path_for_chat(title),
                )
                chat["last_filled"] = None
                if learned.get("learned_correction"):
                    ov.log(f"[口吻学习] 已吸收人工回复纠偏：「{text}」")
                if learned.get("learned_sample"):
                    ov.refresh_persona_ui()
            chat["history"].append((who, text, name))
            # 旁路收集钩子：全量落盘（不受群聊噪点过滤影响，确保 MIBO 记忆完整）
            if batch is None:
                if index >= replayed:
                    collector.collect(title, who, name, text)
                ov.log_message(who, text, name, chat=title)
            if who == "her" and name:
                if name in chat["senders"]:
                    chat["senders"].remove(name)
                chat["senders"].insert(0, name)
        ov.set_targets(title, chat["senders"], target_of(title))
        ov.set_sample_count(style_sample_count(list(chat["history"])) + persona.stats(path=persona.path_for_chat(title))["samples"])

        if not new:
            continue
        if new[-1][0] != "her":
            # 己方回复后取消防抖、清除待发保护，静默淡出建议条
            chat["rev"] += 1
            _clear_regen_state(chat)
            state["debounce"].pop(title, None)
            if state["rerun"] and state["rerun"][0] == title:
                state["rerun"] = None
            if state["active_title"] == title:
                state["cancel"].set()
            chat["result"] = None
            if title == ov.current_chat():
                ov.set_pending_refresh(False)
                ov.set_busy(False)
                ov.set_status("你已回复，等待对方的新消息")
            continue

        if settings.is_chat_reply_muted(title):
            chat["result"] = None
            _clear_regen_state(chat)
            continue

        is_group = bool(chat["senders"]) or any(name for _, name, _ in new)
        her_texts = [text for who, _, text in new if who == "her"]

        # 护栏 1：群聊噪点过滤（纯表情/单字/笑声/附和不冲掉现有合理候选，也不烧 token）
        if is_group and settings.group_noise_filter() and her_texts and all(is_group_noise(t) for t in her_texts):
            continue

        # 护栏 2：待发保护（群聊眼前已有合理建议正在展示时，不粗暴抹掉，仅亮「新消息 · 刷新」提示）
        if (is_group and settings.protect_pending_reply()
                and title == ov.current_chat() and ov.has_active_suggestions()):
            chat["pending_refresh"] = True
            ov.set_pending_refresh(True)
            continue

        chat["rev"] += 1
        chat["result"] = None
        _clear_regen_state(chat)
        if title == ov.current_chat():
            ov.invalidate_replies()

        # 护栏 3：群聊 0.55s 防抖合并连发消息；单聊仍即时触发
        if is_group:
            state["debounce"][title] = (time.monotonic() + _GROUP_DEBOUNCE_SEC, chat["rev"], frame_times)
        else:
            msgs = list(chat["history"])
            request_analysis(title, msgs, frame_times)


def tick():
    pump()
    ov.after(50, tick)


def _accept_reply(title, result):
    """首批可用建议就绪时停表，补齐和排序不重置计时。只在当前任务及会话结果中保留。"""
    times = state["reply_times"]
    if times:
        if len(times) == 3:
            times = state["reply_times"] = (*times, time.perf_counter())
        frame, recognized, drafting, ready = times
        result["latency"] = (recognized - frame, drafting - recognized, ready - drafting)
    chat_of(title)["result"] = result
    if title == ov.current_chat():
        ov.show(result)
    elif not result.get("partial"):
        ov.set_busy(False)


def pump():
    try:
        _try_auto_attach()
        drain()
        _flush_debounced()
        # 硬看门狗：避免任意极端网络/子进程挂起把 state["busy"] 永久锁死
        if state["busy"] and state["busy_since"] and (time.monotonic() - state["busy_since"]) > _BUSY_WATCHDOG_SEC:
            timed_out_title = state["active_title"]
            timed_out_meta = state["active_meta"]
            state["busy"] = False
            state["busy_since"] = 0.0
            state["job_id"] += 1
            state["active_title"] = None
            state["active_meta"] = None
            ov.log("[看门狗] 上次分析超过 65 秒未返回，已自动复位调度状态")
            state["cancel"].set()
            _run_queued()
            if not state["busy"]:
                if timed_out_title and timed_out_title in chats:
                    c = chats[timed_out_title]
                    if timed_out_meta and timed_out_meta.get("pending_on_error"):
                        c["pending_refresh"] = True
                    if timed_out_title == ov.current_chat():
                        ov.set_busy(False)
                        restore = c.get("result") if (timed_out_meta and timed_out_meta.get("preserve_on_error")) else None
                        can_retry = (
                            (timed_out_title == settings.MOMENTS_TITLE and bool(state.get("moment")))
                            or any(m[0] == "her" for m in c["history"])
                        )
                        ov.set_status(
                            "上次请求响应超时，已自动恢复；可点击重试。",
                            "error",
                            retryable=can_retry,
                            restore_result=restore,
                            pending_refresh=bool(c.get("pending_refresh")),
                        )
                else:
                    ov.set_busy(False)
                    ov.set_status("上次请求响应超时，已自动恢复；新消息到来后会继续伴聊。", "error")
        while not update_result.empty():
            latest, url = update_result.get()
            ov.set_update(latest, url)
        while not results.empty():
            kind, r, title, revision, job_id = results.get()
            if job_id == state["retiring"] and kind != "partial":
                state["retiring"] = None
                _run_queued()
                continue
            if job_id != state["job_id"]:
                continue  # 已被看门狗或新任务取代的陈旧回调直接丢弃
            if kind == "partial":
                # 仍然有效的首稿可直接点选，后台继续完成排序。
                if (not state["cancel"].is_set() and title in chats and revision == chats[title]["rev"]
                        and capture_on.is_set()
                        and not settings.is_chat_reply_muted(title)
                        and (title != settings.MOMENTS_TITLE or bool(state.get("moment")))):
                    _accept_reply(title, r)
                continue
            meta = state["active_meta"] if (state["active_meta"] and state["active_meta"].get("job_id") == job_id) else None
            state["busy"] = False
            state["busy_since"] = 0.0
            state["active_title"] = None
            state["active_meta"] = None
            _run_queued()
            if state["busy"]:
                continue
            if (state["cancel"].is_set() or title not in chats or revision != chats[title]["rev"]
                    or not capture_on.is_set() or settings.is_chat_reply_muted(title)
                    or (title == settings.MOMENTS_TITLE and not state.get("moment"))):
                if title == ov.current_chat():
                    ov.set_busy(False)
                continue
            if kind == "ok":
                chats[title]["avoid"] = list(meta["avoid"]) if meta else []
                chats[title]["pending_refresh"] = False
                _accept_reply(title, r)
            else:
                if meta and meta.get("pending_on_error"):
                    chats[title]["pending_refresh"] = True
                ov.log(r)
                if title == ov.current_chat():
                    ov.set_busy(False)
                    restore = chats[title].get("result") if (meta and meta.get("preserve_on_error")) else None
                    can_retry = (
                        (title == settings.MOMENTS_TITLE and bool(state.get("moment")))
                        or any(m[0] == "her" for m in chats[title]["history"])
                    )
                    err_txt = str(r or "")
                    # 将关键可读错误信息直接展示给用户（如 Gemini 个人 OAuth 停用、未登录、避重失败等）
                    short_err = err_txt.replace("分析失败: ", "").replace("评论生成失败: ", "").strip()[:90]
                    ov.set_status(
                        short_err or "生成失败，请检查网络和服务设置；可点击重试。",
                        "error",
                        retryable=can_retry,
                        restore_result=restore,
                        pending_refresh=bool(chats[title].get("pending_refresh")),
                    )
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    single_instance.acquire_single_instance(replace_existing=True)
    settings.initialize_codex_speed()
    ctypes.windll.user32.SetProcessDPIAware()
    q = multiprocessing.Queue()
    commands = multiprocessing.Queue()
    generation = multiprocessing.Value("q", 0)
    verified = multiprocessing.Value("q", 0)
    capture_on = multiprocessing.Event()
    debug_on = multiprocessing.Event()
    child = dbg = None
    ov = Overlay(on_fill=fill_reply, on_toggle_capture=on_toggle_capture,
                 on_target_change=on_target_change, on_toggle_debug=set_debug,
                 on_language_changed=on_language_changed,
                 on_toggle_reply_mute=on_toggle_reply_mute,
                 on_manual_refresh=on_manual_refresh,
                 on_relationship_change=on_relationship_change,
                 on_name_corrected=on_name_corrected,
                 result_of=lambda t: chats.get(t, {}).get("result"))
    capture_on.set()
    ov.set_host_hwnd(None)
    _try_auto_attach()
    relay = threading.Thread(target=relay_messages, daemon=True)
    relay.start()
    if settings.debug_view():
        set_debug(True)
    ready_cli = settings.connection_mode() == "cli" and bool(settings.cli_agent() or cli_agents.find_best_ready_agent())
    if not ready_cli and not settings.has_llm_key():
        ov.set_status("请先在设置中配置模型或连接 CLI Agent", "warning")
        ov.after(0, lambda: ov.open_settings(tab=2))
    if settings.check_update() and update.parse_current_version(VERSION):
        threading.Thread(target=check_update_bg, daemon=True).start()
    ov.after(50, tick)
    try:
        ov.run()
    finally:
        if child is not None:
            child.terminate()
        q.cancel_join_thread()
        q.put(None)
        relay.join(timeout=0.3)
        single_instance.release_single_instance()
