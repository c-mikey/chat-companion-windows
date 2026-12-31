# -*- coding: utf-8 -*-
"""旁路消息收集通道：将面板上开启「同步」的会话 OCR 新消息按会话追加落盘为 JSONL。

给个人 AI 助手（MIBO）提供纯本地文件接口（%USERPROFILE%\\JevChat-collected\\<会话名>.jsonl）。
无网络上传、无端口监听、无新增账号或密钥；写失败静默返回 False，绝不影响主程序。
"""
from __future__ import annotations

import json
import os
import re
from collections import OrderedDict
from datetime import datetime
from typing import Callable

from app import settings
from app.chatapps import split_title
from app.history_resume import replayed_rows, skip_replayed_prefix
from app.log_order import LogOrder
from app.timeline import Batch

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_APP_FOLDERS = {"qq": "QQ", "feishu": "飞书", "kakaotalk": "KakaoTalk"}
_indexes = OrderedDict()


def collected_dir() -> str:
    """收集目录：读取 settings.collected_dir()（默认 %USERPROFILE%\\JevChat-collected\\，支持自定义）。"""
    return settings.collected_dir()


def app_collected_dir(app_key: str, base_dir: str | None = None) -> str:
    root = base_dir or collected_dir()
    key, _, label = app_key.partition(":")
    folder = _APP_FOLDERS.get(key)
    if folder and label:
        return os.path.join(root, folder, sanitize_filename(label))
    return os.path.join(root, folder) if folder else root


def sanitize_filename(chat_name: str) -> str:
    """将会话名清洗为安全的 Windows 文件名主干（不含扩展名）。"""
    cleaned = _INVALID_CHARS.sub("_", str(chat_name or "").strip())
    cleaned = cleaned.strip(" .")
    if not cleaned:
        return "unnamed"
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}_"
    return cleaned[:120]


def chat_file_path(chat_name: str, base_dir: str | None = None, *, strict: bool = False) -> str:
    """Windows 文件名可能因截断、替换符号或忽略大小写而重名，按首条记录核对归属。"""
    title = chat_name.strip()
    app_key, name = split_title(title)
    root = app_collected_dir(app_key, base_dir)
    stem = sanitize_filename(name)
    record_title = name if app_key == "wechat" else title
    app, _, account = app_key.partition(":")
    available = None
    higher = None
    number = 0
    while True:
        if higher is None:
            number += 1
        elif higher:
            number = higher.pop()
        else:
            return available
        suffix = "" if number == 1 else f" ({number})"
        path = os.path.join(root, f"{stem}{suffix}.jsonl")
        try:
            with open(path, "rb") as existing:
                first = existing.readline(1024 * 1024)
            if not first:
                if available is None:
                    available = path
                continue
            record = json.loads(first)
        except FileNotFoundError:
            if available is None:
                available = path
            # 更名可能腾出无编号的文件名，先检查已有的高编号，避免另起一份。
            if higher is None:
                pattern = re.compile(re.escape(stem) + r" \(([1-9]\d*)\)\.jsonl", re.IGNORECASE)
                try:
                    with os.scandir(root) as entries:
                        higher = sorted((int(m[1]) for entry in entries
                                         if (m := pattern.fullmatch(entry.name)) and int(m[1]) > number),
                                        reverse=True)
                except FileNotFoundError:
                    return available
            continue
        except ValueError:
            record = None
        if not isinstance(record, dict) or not isinstance(record.get("chat"), str):
            if strict and number == 1:
                raise ValueError("聊天记录格式异常，请先检查原文件。")
            continue
        if (record["chat"] == record_title and record.get("app", "wechat") == app
                and record.get("account", "") == account):
            return path


def replayed_count(chat_name: str, lines: list) -> int:
    """只在首次采集时检查同步日志，文件不可读时仍正常展示消息。"""
    try:
        title = settings.conversation_name(chat_name)
        if len(lines) >= 2 and title and settings.is_chat_synced(title):
            return skip_replayed_prefix(chat_file_path(title), title, lines)
    except (OSError, ValueError):
        pass
    return 0


def _record(title, who, name, text, stamp):
    app_key, original_name = split_title(title)
    record = {
        "ts": stamp.isoformat(timespec="seconds"),
        "chat": original_name if app_key == "wechat" else title,
        "who": "me" if who == "me" else "her",
        "name": (str(name).strip() if name else "") or None,
        "text": text,
    }
    if app_key != "wechat":
        record["app"], _, label = app_key.partition(":")
        if label:
            record["account"] = label
    return record


def _version(path):
    try:
        stat = os.stat(path)
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


@settings._config_transaction
def collect_batch(chat_name: str, batch: Batch, *, first: bool) -> set[str]:
    """同一帧一次追加，返回已经在文件中找到的消息 ID。时间校正不改写旧行。"""
    repeated = set()
    try:
        title = settings.conversation_name(chat_name)
        if not title or not settings.is_chat_synced(title):
            return repeated
        path = chat_file_path(title)
        key = (path, title)
        # 构建时只留顺序索引，不缓存日志原文。改名、外部修改或写入失败都须重建。
        version, index = _indexes.pop(key, (None, None))
        if index is None or version != _version(path):
            index = LogOrder(path, title)
        if first or (batch.added and not batch.live):
            saved, at_end = replayed_rows(path, title, [e.message for e in batch.added],
                                         [e.stamp.isoformat(timespec="seconds") if e.source == "label" else None
                                          for e in batch.added])
            ids = [e.uid for e in batch.added[:len(saved)]]
            repeated.update(ids)
            if at_end:
                index.bind_replay(ids)
            index.bind_existing({uid: row["msg_id"] for uid, row in zip(ids, saved)
                                 if isinstance(row.get("msg_id"), str)})
        for entry in batch.updated + batch.added[:len(repeated)]:
            if entry.stamp:
                index.note_time(entry.uid, entry.stamp, entry.source)
        rows = []
        for entry in batch.added:
            if entry.uid in repeated:
                continue
            row = _record(title, *entry.message, entry.stamp or entry.captured)
            row.update(msg_id=entry.uid, time_source=entry.source,
                       captured_at=entry.captured.isoformat(timespec="seconds"))
            if entry.before:
                row["before_ts"] = entry.before.isoformat(timespec="seconds")
            rows.append(row)
        if rows:
            index.assign(rows, batch.order)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as stream:
                stream.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        _indexes[key] = (_version(path), index)
        if len(_indexes) > 4:
            _indexes.popitem(last=False)
    except (OSError, ValueError, OverflowError, RecursionError):
        pass  # 与单条同步一样，文件不可用时不阻断实时识别。
    return repeated


@settings._config_transaction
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

        record = _record(title, who, name, body, datetime.now().astimezone())
        line = json.dumps(record, ensure_ascii=False) + "\n"
        # 与更名共用配置锁，避免解析旧名后、实际写入前恰好移动了文件。
        path = chat_file_path(title, base_dir=base_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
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
