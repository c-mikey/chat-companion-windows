"""为只追加的 JSONL 聊天记录分配可持久化的会话顺序。"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
import json
import math

from app.chatapps import split_title


_STEP = 1024
_TIME_RANK = {"group": 1, "label": 2}
_TIME_UPDATE_KEYS = {"msg_id", "ts", "time_source"}
_Order = int | float
_Time = tuple[datetime, str]


def _chat_time(row: dict) -> _Time | None:
    source = row.get("time_source")
    if not isinstance(source, str) or source not in _TIME_RANK:
        return None
    stamp = row.get("ts")
    if isinstance(stamp, str):
        if stamp.endswith("Z"):
            stamp = stamp[:-1] + "+00:00"
        try:
            when = datetime.fromisoformat(stamp)
            if when.utcoffset() is not None:
                return when, source
        except ValueError:
            pass
    return None


@dataclass(slots=True)
class _LogRow:
    order: _Order
    msg_id: str | None
    time: _Time | None

    def upgrade_time(self, time: _Time) -> bool:
        if self.time is not None and _TIME_RANK[time[1]] <= _TIME_RANK[self.time[1]]:
            return False
        self.time = time
        return True


def _between(left: _Order, right: _Order, count: int) -> list[_Order]:
    floor = math.floor(left)
    ceiling = math.ceil(right)
    if ceiling - floor > count:
        return [floor + (ceiling - floor) * index // (count + 1)
                for index in range(1, count + 1)]

    start = Fraction(left)
    step = (Fraction(right) - start) / (count + 1)
    values = [float(start + step * index) for index in range(1, count + 1)]
    limits = [left, *values, right]
    if all(low < high for low, high in zip(limits, limits[1:])):
        return values

    # 四舍五入后等距值可能重复，逐一检查还能表示的浮点值。
    values = []
    for _ in range(count):
        rounded = float(left)
        value = rounded if rounded > left else math.nextafter(rounded, math.inf)
        if value >= right:
            raise OverflowError("聊天记录顺序间隔已耗尽")
        values.append(value)
        left = value
    return values


class LogOrder:
    def __init__(self, path: str, title: str):
        self._ids: dict[str, _LogRow] = {}
        self._physical: list[_LogRow] = []
        self._pending_times: dict[str, dict[str, str]] = {}
        title = title.strip()
        scope, chat = split_title(title)
        app, _, account = scope.partition(":")
        owner = chat if app == "wechat" else title
        if chat:
            self._load(path, owner, app, account)
        self._orders = sorted({row.order for row in self._physical})
        self._times = sorted((row.time[0], row.order) for row in self._physical if row.time is not None)

    def _load(self, path: str, owner: str, app: str, account: str) -> None:
        try:
            stream = open(path, "rb")
        except FileNotFoundError:
            return
        with stream:
            for line_number, line in enumerate(stream, start=1):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (not isinstance(row, dict) or row.get("chat") != owner
                        or row.get("app", "wechat") != app or row.get("account", "") != account):
                    continue
                order = row.get("order", line_number * _STEP)
                if type(order) not in (int, float) or isinstance(order, float) and not math.isfinite(order):
                    continue
                self._load_time_updates(row.get("time_updates"))
                msg_id = row.get("msg_id")
                if not isinstance(msg_id, str) or not msg_id or msg_id in self._ids:
                    msg_id = None
                entry = _LogRow(order, msg_id, _chat_time(row))
                self._physical.append(entry)
                if msg_id is not None:
                    self._ids[msg_id] = entry

    def _load_time_updates(self, updates) -> None:
        if not isinstance(updates, list):
            return
        for update in updates:
            if not isinstance(update, dict) or update.keys() != _TIME_UPDATE_KEYS:
                continue
            msg_id = update["msg_id"]
            entry = self._ids.get(msg_id) if isinstance(msg_id, str) else None
            time = _chat_time(update)
            if entry is not None and time is not None:
                entry.upgrade_time(time)

    def bind_replay(self, ids: list[str]) -> None:
        """由调用方确认后，给文件末尾重放的记录关联本轮 ID。"""
        if ids and len(ids) <= len(self._physical):
            for msg_id, entry in zip(ids, self._physical[-len(ids):]):
                self._ids.setdefault(msg_id, entry)

    def bind_existing(self, pairs: dict[str, str]) -> None:
        """给已确认重放的记录关联本轮 ID，字典值为已写入的 ID。"""
        for current_id, saved_id in pairs.items():
            entry = self._ids.get(saved_id)
            if entry is not None:
                self._ids.setdefault(current_id, entry)

    def note_time(self, uid: str, stamp: datetime, source: str) -> None:
        """记录已同步消息的新时间，随下一条实际追加的消息保存。"""
        if not isinstance(uid, str) or not isinstance(source, str) or source not in _TIME_RANK:
            return
        entry = self._ids.get(uid)
        if entry is None or entry.msg_id is None or not isinstance(stamp, datetime):
            return
        try:
            update = {"msg_id": entry.msg_id, "ts": stamp.isoformat(), "time_source": source}
        except (TypeError, ValueError, OverflowError):
            return
        time = _chat_time(update)
        previous = entry.time
        if time is None or not entry.upgrade_time(time):
            return
        if previous is not None:
            self._times.pop(bisect_left(self._times, (previous[0], entry.order)))
        insort(self._times, (time[0], entry.order))
        self._pending_times[entry.msg_id] = update

    def _allocate(self, count: int, left: _Order | None, right: _Order | None,
                  *, prefer_right: bool = False) -> list[_Order]:
        if not count:
            return []
        orders = self._orders
        first = bisect_right(orders, left) if left is not None else 0
        last = bisect_left(orders, right) if right is not None else len(orders)
        if right is None and (left is None or first == len(orders)):
            tail = math.ceil(orders[-1]) if orders else 0
            return [tail + index * _STEP for index in range(1, count + 1)]

        # 有两个屏内锚点时优先紧接左锚点，仅有右锚点时优先紧贴右侧。
        candidates = (range(last, first - 1, -1) if left is None or prefer_right
                      else range(first, last + 1))
        for index in candidates:
            if index == 0:
                head = math.floor(orders[0])
                return [head - distance * _STEP for distance in range(count, 0, -1)]
            if index == len(orders):
                tail = math.ceil(orders[-1])
                return [tail + distance * _STEP for distance in range(1, count + 1)]
            try:
                return _between(orders[index - 1], orders[index], count)
            except OverflowError:
                continue
        raise OverflowError("聊天记录顺序间隔已耗尽")

    def _from_times(self, stamps: list[datetime | None]) -> list[_Order]:
        bounds: list[_Order | None] = []
        right = None
        for stamp in reversed(stamps):
            if stamp is not None:
                index = bisect_right(self._times, (stamp, math.inf))
                if index < len(self._times):
                    upper = self._times[index][1]
                    right = min(right, upper) if right is not None else upper
            bounds.append(right)

        assigned = []
        left = None
        count = 0
        right = bounds[-1]
        for bound in reversed(bounds):
            if bound != right:
                assigned.extend(self._allocate(count, left, right, prefer_right=True))
                left, right, count = right, bound, 0
            count += 1
        # 缺少可比较的时间时续写到逻辑末尾。
        assigned.extend(self._allocate(count, left if right is not None else None, right,
                                       prefer_right=True))
        return assigned

    def assign(self, rows: list[dict], visible_order: list[str]) -> None:
        """按屏内先后为本次待写入的消息填充 order，随后更新内存索引。"""
        if not rows:
            return
        positions = {row["msg_id"]: index for index, row in enumerate(rows)}
        if len(positions) != len(rows) or any(msg_id in self._ids for msg_id in positions):
            raise ValueError("待写入的聊天消息 ID 已存在")

        assigned = []
        start = seen = 0
        left = None
        for msg_id in visible_order:
            if msg_id in positions:
                seen = max(seen, positions[msg_id] + 1)
                continue
            entry = self._ids.get(msg_id)
            if entry is not None and (left is None or entry.order > left):
                assigned.extend(self._allocate(seen - start, left, entry.order))
                start, left = seen, entry.order

        times = [_chat_time(row) for row in rows]
        if left is None:
            assigned = self._from_times([time[0] if time else None for time in times])
        else:
            assigned.extend(self._allocate(len(rows) - start, left, None))

        for row, order, time in zip(rows, assigned, times):
            entry = _LogRow(order, row["msg_id"], time)
            row["order"] = order
            self._ids[row["msg_id"]] = entry
            self._physical.append(entry)
            insort(self._orders, order)
            if time is not None:
                insort(self._times, (time[0], order))
        if self._pending_times:
            rows[0]["time_updates"] = list(self._pending_times.values())
            self._pending_times.clear()
