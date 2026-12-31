"""用本地同步日志识别首次 OCR 批次中的已采集前缀。"""

from __future__ import annotations

import json
import math
import os

from app.chatapps import split_title

_TAIL_BYTES = 256 * 1024
_TAIL_RECORDS = 256
_Message = tuple[str, str | None, str]


def _message(record, title: str, app: str, account: str) -> _Message | None:
    if (not isinstance(record, dict) or record.get("chat") != title
            or record.get("app", "wechat") != app or record.get("account", "") != account):
        return None
    who, name, text = record.get("who"), record.get("name"), record.get("text")
    if who not in ("me", "her") or not isinstance(text, str) or not text:
        return None
    if name is not None and not isinstance(name, str):
        return None
    return who, name, text


def replayed_rows(file_path: str, title: str, lines: list[_Message], stamps=None):
    """返回匹配的日志行及是否恰好是物理末尾。补录后，逻辑末尾未必在文件末尾。"""
    if not lines or (len(lines) < 2 and not stamps):
        return [], False
    title = title.strip()
    scope, chat = split_title(title)
    app, _, account = scope.partition(":")
    record_title = chat if app == "wechat" else title
    if not chat:
        return [], False

    try:
        with open(file_path, "rb") as file:
            end = file.seek(0, os.SEEK_END)
            start = max(0, end - _TAIL_BYTES)
            file.seek(start)
            data = file.read(end - start)
    except (OSError, ValueError):
        return [], False
    if start:
        _, _, data = data.partition(b"\n")

    # 坏行和不同会话的行保留为断点，避免把分隔两侧拼成一段。
    records = []
    by_id = {}
    for line in data.splitlines()[-_TAIL_RECORDS:]:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            row = None
        item = _message(row, record_title, app, account)
        records.append((item, row if item else {}))
        if not item:
            continue
        if isinstance(row.get("msg_id"), str):
            by_id[row["msg_id"]] = row
        corrections = row.get("time_updates")
        if isinstance(corrections, list):
            for edit in corrections:
                if not isinstance(edit, dict) or not isinstance(edit.get("msg_id"), str):
                    continue
                old = by_id.get(edit["msg_id"])
                if (old and edit.get("time_source") in ("label", "group") and isinstance(edit.get("ts"), str)
                        and old.get("time_source") != "label"):
                    old.update(ts=edit["ts"], time_source=edit["time_source"])
    physical = records.copy()
    if all(type(row.get("order")) in (float, int) and math.isfinite(row["order"]) for _, row in records):
        records.sort(key=lambda pair: pair[1]["order"])
    history = [item for item, _ in records]
    visible = [(who, (name.strip() or None) if name else None, text)
               for who, name, text in lines]
    matched = []
    for index in range(len(history)):
        size = min(len(visible), len(history) - index)
        # 整屏均匹配时允许停在旧记录中部，否则交界处必须是日志末尾。
        if history[index:index + size] != visible[:size]:
            continue
        segment = records[index:index + size]
        if stamps and any(stamp and row.get("time_source") in ("label", "group") and row.get("ts") != stamp
                          for stamp, (_, row) in zip(stamps, segment)):
            continue
        texts = {text for _, _, text in visible[:size]}
        # 一条普通短句不足以判重。仅允许明确到同一分钟、同发言人和同正文的独立标记。
        single = (size == 1 and stamps and stamps[0] and segment[0][1].get("time_source") == "label"
                  and segment[0][1].get("ts") == stamps[0])
        if (len(texts) < 2 and not single) or not any(sum(char.isalnum() for char in text) >= 4 for text in texts):
            continue
        if matched:
            return [], False
        matched = segment
    return [row for _, row in matched], bool(matched and matched == physical[-len(matched):])


def skip_replayed_prefix(file_path: str, title: str, lines: list[_Message]) -> int:
    return len(replayed_rows(file_path, title, lines)[0])
