"""在同一会话中利用时间分隔条和相邻画面的重合消息还原顺序。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import uuid4

from app.time_labels import find_labels

Message = tuple[str, str | None, str]
_RANK = {"capture": 0, "group": 1, "label": 2}


@dataclass(frozen=True)
class Entry:
    uid: str
    message: Message
    captured: datetime
    stamp: datetime | None = None
    source: str = "capture"
    before: datetime | None = None

    def display_time(self, today):
        value = self.stamp or self.before or self.captured
        if value.date() == today:
            pattern = "%H:%M"
        elif value.year == today.year:
            pattern = "%m月%d日 %H:%M"
        else:
            pattern = "%Y年%m月%d日 %H:%M"
        if self.before and not self.stamp:
            return value.strftime(pattern) + " 前"
        prefix = {"capture": "采集 ", "group": "约 ", "label": ""}[self.source]
        return prefix + value.strftime(pattern)


@dataclass(frozen=True)
class Batch:
    order: list[str]
    added: list[Entry]
    updated: list[Entry]
    live: list[Entry]

    def apply(self, existing):
        entries = {e.uid: e for e in existing}
        entries.update((e.uid, e) for e in self.added + self.updated)
        return [entries[key] for key in self.order if key in entries]


def observed(lines, boxes, width, now):
    """分隔条只向下生效。首条标明分钟，后续气泡只知道所属时间组。"""
    labels = iter(find_labels(boxes, width, now))
    marker = next(labels, None)
    stamp = None
    result = []
    for who, name, text, y in lines:
        source = "group" if stamp else "capture"
        while marker and marker[0] <= y:
            bottom, stamp = marker
            # 分隔条与文字之间还夹着图片时，不给后面的文字标注精确分钟。
            intervening = any(bottom < t < y and k == "image" for _, t, _, _, k, _ in boxes)
            source = "group" if intervening else "label"
            marker = next(labels, None)
        upper = marker[1] if not stamp and marker else None
        result.append(Entry(uuid4().hex, (who, name, text), now, stamp, source, upper))
    return result


def _match(entries, frame, similar, fragment, moving_up):
    """同一屏的两个气泡不能同时认领同一旧消息。先占用精确匹配，再处理 OCR 抖动。"""
    matches = {}
    used = set()
    exact = {}
    for index, row in enumerate(entries):
        who, _, text = row.message
        exact.setdefault((who, text), []).append(index)
    indices = range(len(frame) - 1, -1, -1) if moving_up else range(len(frame))
    for fuzzy in (False, True):
        for i in indices:
            item = frame[i]
            if i in matches:
                continue
            who, name, text = item.message
            candidates = range(len(entries)) if fuzzy else exact.get((who, text), ())
            for j in (reversed(candidates) if moving_up else candidates):
                if j in used:
                    continue
                row = entries[j]
                w, n, body = row.message
                if w != who or (name and n and name != n):
                    continue
                if item.stamp and row.stamp and item.stamp != row.stamp:
                    continue
                if fuzzy and not fragment(i, body):
                    if min(len(body), len(text)) < 4 or not similar(body, text):
                        continue
                    if (tuple(c for c in body if c.isdecimal()) != tuple(c for c in text if c.isdecimal())):
                        continue
                matches[i] = j
                used.add(j)
                break
    return matches


def _time_slot(entries, stamp):
    """完全翻过一屏时，用相邻时间组定位。采集时间不能作为精确发送时间。"""
    for i, row in enumerate(entries):
        if row.stamp and row.stamp > stamp:
            return i
    return len(entries)


class Timeline:
    LIMIT = 500

    def __init__(self):
        self.entries: list[Entry] = []
        self.position = None
        self.first_visible = None

    def ingest(self, frame, similar, fragment, position=None):
        entries = self.entries
        away = position is not None and position < 0.98
        moving_up = away and ((self.position is None and bool(entries)) or
                              (self.position is not None and position < self.position - 0.01))
        matches = _match(entries, frame, similar, fragment, moving_up)
        updated = []
        for i, j in matches.items():
            old, item = entries[j], frame[i]
            if _RANK[item.source] > _RANK[old.source]:
                entries[j] = replace(old, stamp=item.stamp, source=item.source, before=None)
                updated.append(entries[j])
            elif not old.stamp and not old.before and item.before:
                entries[j] = replace(old, before=item.before)
                updated.append(entries[j])

        # 先确定每一段新读到的消息应插在哪个旧气泡之前。同一分钟沿用画面顺序。
        if position is not None:
            self.position = position
        first_stamp = next((e.stamp or e.before for e in frame if e.stamp or e.before), None)
        has_clock = any(e.stamp for e in entries)
        slot = len(entries)
        if not matches and entries:
            if first_stamp:
                slot = _time_slot(entries, first_stamp)
                if not has_clock and first_stamp.date() < entries[0].captured.date():
                    slot = 0
            if moving_up and slot == len(entries):
                slot = next((j for j, e in enumerate(entries) if e.uid == self.first_visible), 0)

        inserts = {}
        live = []
        right = [None] * len(frame)
        next_known = None
        for i in reversed(range(len(frame))):
            if i in matches:
                next_known = matches[i]
            right[i] = next_known
        previous = None
        visible = []
        for i, item in enumerate(frame):
            if i in matches:
                j = matches[i]
                slot = j + 1
                previous = entries[j]
                visible.append(previous.uid)
                continue
            if right[i] is not None:
                slot = right[i]
            elif item.stamp and has_clock and slot < len(entries) and not moving_up:
                slot = max(slot, _time_slot(entries, item.stamp))
            if (not item.stamp and previous and previous.stamp
                    and item.captured - previous.captured < timedelta(minutes=5)):
                item = replace(item, stamp=previous.stamp, source="group", before=None)
            inserts.setdefault(slot, []).append(item)
            visible.append(item.uid)
            previous = item
            if slot == len(entries) and not away and not moving_up:
                live.append(item)

        if visible:
            self.first_visible = visible[0]
        if not inserts and not updated:
            return None
        added = [item for slot in sorted(inserts) for item in inserts[slot]]
        for slot in sorted(inserts, reverse=True):
            entries[slot:slot] = inserts[slot]
        order = [e.uid for e in entries]
        if len(entries) > self.LIMIT:
            # 持续上翻时保留视口两端和最新消息，避免刚补的最早一屏立即被淘汰。
            keep = set(visible)
            for e in reversed(entries):
                if len(keep) >= self.LIMIT:
                    break
                keep.add(e.uid)
            self.entries = [e for e in entries if e.uid in keep]
        return Batch(order, added, updated, live)
