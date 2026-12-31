"""把已确认属于同一会话的同步记录随更名迁移，保存设置失败时恢复原件。"""
from __future__ import annotations

import json
from heapq import merge as merge_sorted
import os
import tempfile
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from app import collector, settings
from app.chatapps import split_title


def _version(path: Path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _rows(path, owners, title, app, account):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                raise ValueError("聊天记录中有无法读取的行，请先检查原文件。") from None
            if (not isinstance(row, dict) or not isinstance(row.get("chat"), str) or row["chat"] not in owners
                    or row.get("app", "wechat") != app or row.get("account", "") != account):
                raise ValueError("记录中含有其他会话或账号，已取消更名。")
            row["chat"] = title
            yield row


def _timestamp(row):
    try:
        return datetime.fromisoformat(str(row.get("ts", "")).replace("Z", "+00:00")).timestamp()
    except (ValueError, OSError, OverflowError):
        return float("-inf")  # 旧版无时间字段的记录保留原顺序，放在最前面。


def _merge_logs(groups):
    """仅显式合并会话时重排。先还原每个文件内补录的先后，再合并两条时间线。"""
    numbered = False
    for rows in groups:
        if any("order" in row for row in rows):
            numbered = True
            rows[:] = [row for _, row in sorted(enumerate(rows, 1),
                        key=lambda pair: pair[1].get("order", pair[0] * 1024))]
        else:
            rows.sort(key=_timestamp)
    for number, row in enumerate(merge_sorted(*groups, key=_timestamp), 1):
        if numbered:
            row["order"] = number * 1024
        yield row


@contextmanager
def migrate_history(sources: set[str], target: str, root: str, *, merge: bool):
    """调用方在同一配置锁内保存设置。只迁移当前同步目录中已核实的文件。"""
    scope, name = split_title(target)
    app, _, account = scope.partition(":")
    if any(split_title(key)[0] != scope for key in sources):
        raise ValueError("不能跨应用或账号迁移聊天记录。")
    titles = sources | {target}
    owners = {split_title(key)[1] if app == "wechat" else key for key in titles}
    record_title = name if app == "wechat" else target
    paths = {}
    for key in [target, *sorted(sources - {target})]:
        path = Path(collector.chat_file_path(key, root, strict=True))
        if path.is_symlink():
            raise ValueError("聊天记录是链接，无法安全更名。")
        if key == target:
            destination = path
        if path.is_file():
            if key == target and not merge:
                raise settings.ChatNameConflict("已有同名记录，请确认合并。")
            paths[path] = _version(path)

    if not paths or (len(paths) == 1 and destination in paths):
        yield
        return

    # 新旧名称经 Windows 文件名清洗后可能相同。复用即将腾出的原文件名。
    preferred = destination.with_name(collector.sanitize_filename(name) + ".jsonl")
    if destination not in paths and preferred in paths:
        destination = preferred

    moved = {}
    published = False
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent,
                                     prefix=".jev-", suffix=".tmp", delete=False) as output:
        staged = Path(output.name)
    try:
        sources = [_rows(path, owners, record_title, app, account) for path in paths]
        rows = sources[0] if len(sources) == 1 else _merge_logs([list(group) for group in sources])
        with staged.open("w", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        for path, version in paths.items():
            if _version(path) != version:
                raise OSError("迁移期间聊天记录有变动。")
            rollback = staged.with_suffix(f".{len(moved)}.orig")
            path.rename(rollback)
            moved[path] = rollback
        staged.rename(destination)
        published = True
        yield
    except BaseException:
        if published:
            destination.unlink()
        for path, rollback in reversed(moved.items()):
            rollback.rename(path)
        raise
    else:
        for rollback in moved.values():
            with suppress(OSError):
                rollback.unlink()
    finally:
        staged.unlink(missing_ok=True)
