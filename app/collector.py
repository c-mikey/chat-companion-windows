# -*- coding: utf-8 -*-
"""旁路消息收集通道：将面板上开启「同步」的会话 OCR 新消息按会话追加落盘为 JSONL。

给个人 AI 助手（MIBO）提供纯本地文件接口（%USERPROFILE%\\JevChat-collected\\<会话名>.jsonl）。
无网络上传、无端口监听、无新增账号或密钥；写失败静默返回 False，绝不影响主程序。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from itertools import count
from typing import Callable

from app import settings

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def collected_dir() -> str:
    """收集目录：读取 settings.collected_dir()（默认 %USERPROFILE%\\JevChat-collected\\，支持自定义）。"""
    return settings.collected_dir()


def sanitize_filename(chat_name: str) -> str:
    """将会话名清洗为安全的 Windows 文件名主干（不含扩展名）。"""
    cleaned = _INVALID_CHARS.sub("_", str(chat_name or "").strip())
    cleaned = cleaned.strip(" .")
    if not cleaned:
        return "unnamed"
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}_"
    return cleaned[:120]


def chat_file_path(chat_name: str, base_dir: str | None = None) -> str:
    """Windows 文件名可能因截断、替换符号或忽略大小写而重名，按首条记录核对归属。"""
    root = base_dir or collected_dir()
    title = chat_name.strip()
    stem = sanitize_filename(title)
    for number in count(1):
        suffix = "" if number == 1 else f" ({number})"
        path = os.path.join(root, f"{stem}{suffix}.jsonl")
        try:
            with open(path, "rb") as existing:
                first = existing.readline(1024 * 1024)
            if not first:
                return path
            record = json.loads(first)
        except FileNotFoundError:
            return path
        except ValueError:
            continue  # 无法确认归属的旧文件保留原样
        if isinstance(record, dict) and record.get("chat") == title:
            return path


def collect(
    chat_name: str,
    who: str,
    name: str | None,
    text: str,
    *,
    base_dir: str | None = None,
    enabled_fn: Callable[[str], bool] | None = None,
) -> bool:
    """若 chat_name 已开启同步，则将消息追加写入对应的 UTF-8 JSONL 文件。

    任何异常均静默吞掉并返回 False，确保旁路功能绝不阻塞或拖垮主界面。
    """
    try:
        title = settings.conversation_name(chat_name)
        body = str(text or "")
        if not title or not body:
            return False
        check = enabled_fn if enabled_fn is not None else settings.is_chat_synced
        if not check(title):
            return False

        target_dir = base_dir or collected_dir()
        os.makedirs(target_dir, exist_ok=True)
        path = chat_file_path(title, base_dir=target_dir)

        speaker = str(name).strip() if name else None
        record = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "chat": title,
            "who": "me" if who == "me" else "her",
            "name": speaker or None,
            "text": body,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    import tempfile

    assert sanitize_filename('工作/群:测试*?"<>|') == "工作_群_测试_"
    assert sanitize_filename("   ...  ") == "unnamed"
    assert sanitize_filename("CON") == "_CON_"

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = os.path.join(tmp, "JevChat-collected")
        enabled = {"测试/群"}

        # 关着的会话不写
        assert collect("未开启会话", "her", None, "hello", base_dir=out_dir, enabled_fn=enabled.__contains__) is False
        assert not os.path.exists(out_dir)

        # 开着的会话自动建目录并写入 me / her + 群发言人
        assert collect("测试/群", "her", "老王", "真的好东西", base_dir=out_dir, enabled_fn=enabled.__contains__) is True
        assert collect("测试/群", "me", None, "我也觉得", base_dir=out_dir, enabled_fn=enabled.__contains__) is True

        fp = chat_file_path("测试/群", base_dir=out_dir)
        with open(fp, encoding="utf-8") as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
        assert len(rows) == 2
        assert rows[0]["chat"] == "测试/群" and rows[0]["who"] == "her" and rows[0]["name"] == "老王"
        assert rows[0]["text"] == "真的好东西" and "+" in rows[0]["ts"] or rows[0]["ts"].endswith("Z")
        assert rows[1]["who"] == "me" and rows[1]["name"] is None and rows[1]["text"] == "我也觉得"

        # 写失败静默不崩溃（用已存在的文件路径充当目录制造 OSError）
        bad_dir = fp
        assert collect("测试/群", "her", None, "boom", base_dir=bad_dir, enabled_fn=enabled.__contains__) is False

    print("app/collector.py 自测通过")
