# -*- coding: utf-8 -*-
"""整条链的唯一入口：对话 → Jev 判断 → 带着判断起草 3 条 → Jev 排序 → 结构化结果。

平台无关。SSE 消费者、悬浮窗、命令行 demo 都只调 analyze()。
"""
from __future__ import annotations

import concurrent.futures

try:
    from .draft import draft_candidates, draft_moment_comments
    from .jev_client import JevError, ask
    from .questions import JUDGE_QUESTIONS, build_rank_question, build_state, guidance_text
except ImportError:
    from draft import draft_candidates, draft_moment_comments
    from jev_client import JevError, ask
    from questions import JUDGE_QUESTIONS, build_rank_question, build_state, guidance_text

_REPLY_IDX = {"reply_a": 0, "reply_b": 1, "reply_c": 2}


def _add_usage(total: dict, one: dict | None) -> None:
    """两次 Jev 调用的 usage 相加（tokens、cost）；非数字的字段后来的盖掉前面的。"""
    for k, v in (one or {}).items():
        total[k] = total.get(k, 0) + v if isinstance(v, (int, float)) else v


def analyze(messages: list, relationship: str, model: str | None = None,
            timeout: float = 20, context: int = 15, provider: str = "deepseek",
            base_url: str | None = None, reply_to: str | None = None, style: str = "",
            thinking: bool = False, jev_provider: str = "openrouter",
            jev_model: str | None = None,
            extra_samples: list[str] | None = None,
            persona_note: str = "",
            on_partial=None,
            cli_agent: str | None = None,
            use_jev: bool = True, cancelled=None, codex_speed: str = "standard",
            avoid: list[str] | None = None) -> dict:
    """支持两种驱动：
    1. API Key 模式（支持 on_partial：起草与 Jev 并行，先展示可用候选）；
    2. CLI Agent 免 Key 模式（cli_agent 非空）：直接调用本地已登录的大厂 Agent CLI 一站式产出高质量 3 条候选；
    同时：多人微信群聊不再强制依赖 1 对 1 恋爱口径的 Jev 7 题小抄，避免把群友间闲聊误判成「结束话题/留白」。
    """
    state = build_state(messages, relationship, keep=context, reply_to=reply_to)
    is_group = bool((state.get("chat") or {}).get("is_group"))
    usage: dict = {}
    answers: dict = {}
    judged = False

    def _preview(candidates, *, filling=False):
        if not on_partial or (cancelled and cancelled()):
            return
        try:
            on_partial({
                "candidates": candidates, "best_index": 0, "best_reply": candidates[0],
                "scores": [0.0] * len(candidates), "answers": {}, "usage": {},
                "reply_to": reply_to, "partial": True, "filling": filling,
            })
        except Exception:
            pass

    def _run_draft():
        opts = {"avoid": avoid} if avoid else {}
        return draft_candidates(
            messages, relationship, provider=provider, model=model,
            base_url=base_url, timeout=max(timeout, 25) if cli_agent else timeout,
            keep=context, reply_to=reply_to, style=style, thinking=thinking,
            guidance=None, extra_samples=extra_samples, persona_note=persona_note,
            cli_agent=cli_agent, cancelled=cancelled, codex_speed=codex_speed,
            on_incomplete=lambda items: _preview(items, filling=True), **opts,
        )

    if not use_jev:
        candidates = _run_draft()
        if not candidates:
            raise JevError("起草结果没有可用候选回复")
        return {
            "candidates": candidates,
            "best_index": 0,
            "best_reply": candidates[0],
            "scores": [0.0] * len(candidates),
            "answers": {},
            "usage": {},
            "reply_to": reply_to,
        }

    if on_partial is not None:
        def _run_judge():
            if is_group:
                # 群聊跳过 1 对 1 恋爱口径 7 题，省 1 次海外调用且避免误判「平和结束话题」
                return None
            try:
                return ask(state, dict(JUDGE_QUESTIONS), timeout=min(timeout, 12),
                           provider=jev_provider, model=jev_model)
            except JevError:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_draft = pool.submit(_run_draft)
            f_judge = pool.submit(_run_judge)
            candidates = f_draft.result()
            if not candidates:
                raise JevError("起草结果没有可用候选回复")
            _preview(candidates)
            first = f_judge.result()
            if first:
                answers = first.get("answers") or {}
                _add_usage(usage, first.get("usage"))
                judged = True
    else:
        if not is_group:
            try:
                first = ask(state, dict(JUDGE_QUESTIONS), timeout=timeout,
                            provider=jev_provider, model=jev_model)
                answers = first.get("answers") or {}
                _add_usage(usage, first.get("usage"))
                judged = True
            except JevError:
                pass

        opts = {"avoid": avoid} if avoid else {}
        candidates = draft_candidates(messages, relationship, provider=provider, model=model,
                                      base_url=base_url, timeout=max(timeout, 25) if cli_agent else timeout,
                                      keep=context, reply_to=reply_to, style=style, thinking=thinking,
                                      guidance=guidance_text(answers) if (judged and not is_group) else None,
                                      extra_samples=extra_samples,
                                      persona_note=persona_note,
                                      cli_agent=cli_agent, codex_speed=codex_speed, **opts)
        if not candidates:
            raise JevError("起草结果没有可用候选回复")

    questions = {} if (judged or is_group) else dict(JUDGE_QUESTIONS)
    if len(candidates) >= 2:
        questions.update(build_rank_question(candidates))
    # 已被更新的对话取代时，省去尚未发出的第二轮判断。主线程仍按任务 id 拒收旧结果。
    if questions and not (cancelled and cancelled()):
        try:
            second = ask(state, questions, timeout=min(timeout, 12),
                         provider=jev_provider, model=jev_model)
        except JevError:
            if not judged and not is_group and on_partial is None:
                raise
            second = {}
        answers = {**answers, **(second.get("answers") or {})}
        _add_usage(usage, second.get("usage"))

    best_key = (answers.get("best_reply") or {}).get("choice")
    best_index = _REPLY_IDX.get(best_key, 0)  # 解析不出就退第一条
    if best_index >= len(candidates):
        best_index = 0

    probabilities = (answers.get("best_reply") or {}).get("probabilities") or {}
    scores = [0.0, 0.0, 0.0]
    for key, idx in _REPLY_IDX.items():
        try:
            scores[idx] = float(probabilities.get(key, 0.0))
        except (TypeError, ValueError):
            scores[idx] = 0.0  # 脏数据一律按 0 处理

    return {
        "candidates": candidates,
        "best_index": best_index,
        "best_reply": candidates[best_index],
        "scores": scores,
        "answers": answers,
        "usage": usage,
        "reply_to": reply_to,
    }


def analyze_moment(
    ocr_lines: list[str],
    *,
    image_bytes: bytes | None = None,
    reply_to: str | None = None,
    relationship: str = "",
    model: str | None = None,
    timeout: float = 28,
    provider: str = "deepseek",
    base_url: str | None = None,
    style: str = "",
    thinking: bool = False,
    extra_samples: list[str] | None = None,
    persona_note: str = "",
    cli_agent: str | None = None,
    codex_speed: str = "standard",
    avoid: list[str] | None = None,
    cancelled=None,
) -> dict:
    """单条微信朋友圈评论分析入口：返回与聊天建议完全同构的结果 dict，直接复用底部歌词条展示。"""
    opts = {}
    if avoid:
        opts["avoid"] = avoid
    if cancelled is not None:
        opts["cancelled"] = cancelled
    candidates, used_vision = draft_moment_comments(
        ocr_lines,
        image_bytes=image_bytes,
        reply_to=reply_to,
        relationship=relationship,
        provider=provider,
        model=model,
        base_url=base_url,
        timeout=timeout,
        style=style,
        thinking=thinking,
        extra_samples=extra_samples,
        persona_note=persona_note,
        cli_agent=cli_agent,
        codex_speed=codex_speed,
        **opts,
    )
    return {
        "candidates": candidates,
        "best_index": 0,
        "best_reply": candidates[0],
        "scores": [0.0] * len(candidates),
        "answers": {},
        "usage": {},
        "reply_to": reply_to,
        "scene": "moments",
        "used_vision": used_vision,
    }


if __name__ == "__main__":
    # 候选被过滤光时要抛 JevError，不能在取第一条时 IndexError。
    from unittest.mock import patch

    with patch("__main__.ask", return_value={"answers": {}, "usage": {}}), \
         patch("__main__.draft_candidates", return_value=[]):
        try:
            analyze([("her", "hello")], "friends")
            raise SystemExit("应当抛错")
        except JevError as e:
            assert "没有可用候选" in str(e)
    print("engine ok")
