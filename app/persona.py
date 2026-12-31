# -*- coding: utf-8 -*-
"""实时口吻学习引擎：当用户没采纳 AI 建议而人工手打回复（或改写后发送）时，实时记录对比纠偏样本并更新本地口吻画像。

设计原则：
- 100% 本地轻量统计 + JSON 持久化（persona.json，已加入 .gitignore，绝不误传仓库）；
- 零额外 API 调用、零延迟，下一条消息立刻生效；
- 对比纠偏（被弃用的 AI 建议 vs 你实际手打的回复）作为强信号注入起草提示词，让候选迅速逼近本人真实语气；
- 任何读写失败静默降级，绝不影响主流程；支持一键开关与一键清空。
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from difflib import SequenceMatcher

from app import settings

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PERSONA_PATH = os.path.join(_ROOT, "persona.json")

_MAX_SAMPLES = 40
_MAX_CORRECTIONS = 16
_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF]|\[(?:微笑|撇嘴|色|发呆|得意|流泪|害羞|闭嘴|睡|大哭|尴尬|发怒|调皮|"
    r"呲牙|惊讶|难过|囧|抓狂|吐|偷笑|愉快|白眼|傲慢|困|惊恐|憨笑|悠闲|咒骂|疑问|嘘|晕|衰|骷髅|敲打|再见|"
    r"擦汗|抠鼻|鼓掌|坏笑|右哼哼|鄙视|委屈|快哭了|阴险|亲亲|可怜|笑脸|生病|脸红|破涕为笑|恐惧|失望|无语|"
    r"嘿哈|捂脸|奸笑|机智|皱眉|耶|吃瓜|加油|汗|天啊|Emm|社会社会|旺柴|好的|打脸|哇|翻白眼|666|让我看看|叹气|"
    r"苦涩|裂开|嘴唇|爱心|心碎|拥抱|强|弱|握手|胜利|抱拳|勾引|拳头|OK|合十|啤酒|咖啡|蛋糕|玫瑰|凋谢|菜刀|"
    r"炸弹|便便|月亮|太阳|庆祝|礼物|红包|發|福|烟花|爆竹|猪头|跳跳|发抖|转圈)\]"
)


def persona_path() -> str:
    return _PERSONA_PATH


def path_for_chat(title: str) -> str:
    """不同软件的口吻样本、纠偏内容分开保存，原微信路径不变。"""
    from app.chatapps import split_title
    key, _ = split_title(title)
    if key == "wechat":
        return _PERSONA_PATH
    return os.path.join(os.path.dirname(_PERSONA_PATH), f"persona.{key.replace(':', '.')}.json")


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()


def _sim(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _load_raw(path: str | None = None) -> dict:
    p = path or _PERSONA_PATH
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                "samples": list(data.get("samples") or []),
                "corrections": list(data.get("corrections") or []),
            }
    except (OSError, ValueError):
        pass
    return {"samples": [], "corrections": []}


def _save_raw(data: dict, path: str | None = None) -> None:
    p = path or _PERSONA_PATH
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _is_good_sample(text: str) -> bool:
    s = str(text or "").strip()
    if not (2 <= len(s) <= 60):
        return False
    if "http://" in s or "https://" in s or "www." in s:
        return False
    return True


def record_human_reply(
    chat_name: str,
    actual_text: str,
    *,
    last_candidates: list[str] | None = None,
    last_her_text: str | None = None,
    last_filled_text: str | None = None,
    path: str | None = None,
) -> dict:
    """当 OCR 捕捉到用户自己发出的新消息时调用，实时更新原声样本库与对比纠偏库。

    返回 {"learned_sample": bool, "learned_correction": bool, "kind": str}。
    """
    result = {"learned_sample": False, "learned_correction": False, "kind": "skip"}
    if not settings.persona_learning():
        return result
    actual = str(actual_text or "").strip()
    if not _is_good_sample(actual):
        return result

    data = _load_raw(path)
    ts = datetime.now().astimezone().isoformat(timespec="seconds")

    # 1. 收录本人原声短消息（按规范化去重，最新放末尾）
    norm_actual = _norm(actual)
    samples = [s for s in data["samples"] if _norm(s.get("text") if isinstance(s, dict) else s) != norm_actual]
    samples.append({"ts": ts, "chat": str(chat_name or ""), "text": actual})
    data["samples"] = samples[-_MAX_SAMPLES:]
    result["learned_sample"] = True

    # 2. 判断是否构成「人工纠偏」（AI 给过建议，但用户弃用重打 OR 填入后做了明显修改）
    cands = [str(c).strip() for c in (last_candidates or []) if str(c).strip()]
    if cands:
        best_match = max(cands, key=lambda c: _sim(c, actual))
        best_sim = _sim(best_match, actual)
        if best_sim >= 0.92:
            # 用户几乎原样采纳了 AI 建议，不需要记为反面纠偏
            result["kind"] = "accepted"
        else:
            # 弃用所有建议手打（best_sim < 0.55）或填入后大幅润色（0.55~0.92）→ 高价值对比纠偏！
            rejected = last_filled_text if (last_filled_text and _sim(last_filled_text, actual) < 0.92) else cands[0]
            trigger = str(last_her_text or "").strip()[:60]
            entry = {
                "ts": ts,
                "chat": str(chat_name or ""),
                "trigger": trigger,
                "rejected": str(rejected)[:80],
                "actual": actual,
                "kind": "edited" if best_sim >= 0.55 else "rewritten",
            }
            # 同一句不重复记
            corrs = [c for c in data["corrections"] if _norm(c.get("actual", "")) != norm_actual]
            corrs.append(entry)
            data["corrections"] = corrs[-_MAX_CORRECTIONS:]
            result["learned_correction"] = True
            result["kind"] = entry["kind"]
    else:
        result["kind"] = "organic"

    _save_raw(data, path)
    return result


def get_learned_samples(limit: int = 12, path: str | None = None) -> list[str]:
    if not settings.persona_learning():
        return []
    data = _load_raw(path)
    out = []
    for item in data["samples"][-limit:]:
        txt = item.get("text") if isinstance(item, dict) else str(item)
        if txt:
            out.append(txt)
    return out


def get_recent_corrections(limit: int = 5, path: str | None = None) -> list[dict]:
    if not settings.persona_learning():
        return []
    data = _load_raw(path)
    return [c for c in data["corrections"][-limit:] if isinstance(c, dict) and c.get("actual")]


def summarize_profile(path: str | None = None) -> str:
    """基于已学到的本人真实发言，零成本实时提炼客观口吻特征摘要。"""
    if not settings.persona_learning():
        return ""
    texts = get_learned_samples(limit=_MAX_SAMPLES, path=path)
    if len(texts) < 3:
        return ""

    avg_len = sum(len(t) for t in texts) / len(texts)
    excl_rate = sum(1 for t in texts if ("!" in t or "！" in t)) / len(texts)
    tilde_rate = sum(1 for t in texts if ("~" in t or "～" in t)) / len(texts)
    emoji_rate = sum(1 for t in texts if _EMOJI_RE.search(t)) / len(texts)
    period_rate = sum(1 for t in texts if t.endswith("。")) / len(texts)
    space_sep_rate = sum(1 for t in texts if re.search(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]", t)) / len(texts)

    traits: list[str] = []
    if avg_len <= 10:
        traits.append(f"极简短句（平均约 {round(avg_len)} 字）")
    elif avg_len <= 18:
        traits.append(f"偏简洁自然（平均约 {round(avg_len)} 字）")
    else:
        traits.append(f"句长中等（平均约 {round(avg_len)} 字）")

    if excl_rate < 0.12:
        traits.append("很少用感叹号，语气克制不夸张")
    if tilde_rate < 0.10:
        traits.append("不用波浪号卖萌")
    if emoji_rate < 0.12:
        traits.append("几乎不用 emoji")
    elif emoji_rate >= 0.35:
        traits.append("常自然穿插表情")
    if period_rate < 0.10:
        traits.append("句尾不加句号")
    if space_sep_rate >= 0.25:
        traits.append("习惯用空格代替逗号断开短句")

    return "；".join(traits)


def stats(path: str | None = None) -> dict:
    data = _load_raw(path)
    return {
        "samples": len(data["samples"]),
        "corrections": len(data["corrections"]),
        "profile": summarize_profile(path=path),
    }


def clear(path: str | None = None) -> None:
    _save_raw({"samples": [], "corrections": []}, path=path)


def build_prompt_block(path: str | None = None) -> str:
    """生成可直接拼进 core/draft.py 的「实时口吻画像 + 对比纠偏样本」提示词块。"""
    if not settings.persona_learning():
        return ""
    parts: list[str] = []
    profile = summarize_profile(path=path)
    if profile:
        parts.append(f"从我历史真实回复中自动总结的口吻画像：{profile}。")
    corrs = get_recent_corrections(limit=5, path=path)
    if corrs:
        lines = ["我最近几次弃用 AI 建议、亲自手打的真实回复（重点学习这种差距，避免再写出被我弃用的腔调）："]
        for c in corrs:
            trig = c.get("trigger") or ""
            rej = c.get("rejected") or ""
            act = c.get("actual") or ""
            if trig:
                lines.append(f"- 对方说「{trig}」｜弃用建议：「{rej}」→ 我实际回：「{act}」")
            else:
                lines.append(f"- 弃用建议：「{rej}」→ 我实际回：「{act}」")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


if __name__ == "__main__":
    import tempfile
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        pfile = os.path.join(tmp, "persona.json")
        with patch.object(settings, "persona_learning", return_value=True):
            r1 = record_human_reply(
                "珍妮丁丁-交流3群", "能变现就很不错了",
                last_candidates=["哇塞太厉害了吧！怎么做到的能分享一下吗？", "羡慕了，一周1200很稳呀！"],
                last_her_text="哪有这么稳定的",
                path=pfile,
            )
            assert r1["learned_sample"] and r1["learned_correction"] and r1["kind"] == "rewritten"

            # 几乎原样采纳不记为反面纠偏
            r2 = record_human_reply(
                "珍妮丁丁-交流3群", "能变现就很不错了",
                last_candidates=["能变现就很不错了", "其他"],
                last_her_text="测试",
                path=pfile,
            )
            assert r2["learned_correction"] is False and r2["kind"] == "accepted"

            record_human_reply("群A", "先挑最烦的那一步自动化", path=pfile)
            record_human_reply("群A", "底子这东西真学不来", path=pfile)

            block = build_prompt_block(path=pfile)
            assert "能变现就很不错了" in block
            assert "弃用建议" in block
            assert "很少用感叹号" in block
            st = stats(path=pfile)
            assert st["samples"] == 3 and st["corrections"] == 1

            clear(path=pfile)
            assert stats(path=pfile)["samples"] == 0
    print("app/persona.py 自测通过")
