"""Read local WeChat time separators from OCR text and message-pane boxes."""

import re
from calendar import isleap
from datetime import date, datetime, time, timedelta


_ASCII = str.maketrans("０１２３４５６７８９：／－．\u3000\t", "0123456789:/-.  ")
_CLOCK = re.compile(
    r"(?P<prefix>.*?)(?:(?P<period>上午|下午) *)?(?P<hour>[0-9]{1,2}) *: *(?P<minute>[0-9]{2})"
)
_WEEKDAY = re.compile(r"(?:星期|周) *([一二三四五六日天—–-])")
_WEEKDAYS = {day: idx for idx, day in enumerate("一二三四五六日")}
# RapidOCR can read the Monday glyph as a dash in this exact position.
_WEEKDAYS.update({"天": 6, "—": 0, "–": 0, "-": 0})
_RELATIVE_DAYS = {"今天": 0, "昨天": 1, "前天": 2}
_CHINESE_DATE = re.compile(
    r"(?:(?P<year>[0-9]{4}) *年 *)?(?P<month>[0-9]{1,2}) *月 *(?P<day>[0-9]{1,2}) *日"
)
_NUMERIC_DATE = re.compile(
    r"(?:(?P<year>[0-9]{4})(?P<year_sep>[./-]))?(?P<month>[0-9]{1,2})(?P<sep>[./-])(?P<day>[0-9]{1,2})"
)
_MIDNIGHT_LOOKBACK = timedelta(hours=2)
_LABEL_KINDS = {"gray", "panel"}


def parse_label(text: str, now: datetime) -> datetime | None:
    """Return the observed local minute of a complete, standalone time label.

    Weekdays and dates without a year use the latest valid occurrence. A bare
    clock can refer to the previous day only within two hours across midnight.
    A date without a clock gives no minute to attach to a message.
    """
    if now.utcoffset() is None:
        return None
    clock_match = _CLOCK.fullmatch(text.translate(_ASCII).strip())
    if not clock_match:
        return None

    prefix = clock_match["prefix"].strip()
    period = clock_match["period"]
    hour, minute = int(clock_match["hour"]), int(clock_match["minute"])
    if period:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if period == "下午" else 0)

    try:
        clock = time(hour, minute, tzinfo=now.tzinfo)
        today = now.date()
        if not prefix:
            stamp = datetime.combine(today, clock)
            if stamp <= now:
                return stamp
            yesterday = stamp - timedelta(days=1)
            return yesterday if now - yesterday <= _MIDNIGHT_LOOKBACK else None
        if prefix in _RELATIVE_DAYS:
            stamp = datetime.combine(today - timedelta(days=_RELATIVE_DAYS[prefix]), clock)
            return stamp if stamp <= now else None
        weekday = _WEEKDAY.fullmatch(prefix)
        if weekday:
            days = (today.weekday() - _WEEKDAYS[weekday[1]]) % 7
            stamp = datetime.combine(today - timedelta(days=days), clock)
            return stamp if stamp <= now else stamp - timedelta(days=7)

        date_match = _CHINESE_DATE.fullmatch(prefix)
        # Numeric dates need a boundary so a clock digit cannot become a day digit.
        if date_match is None and (clock_match["prefix"].endswith(" ") or period):
            date_match = _NUMERIC_DATE.fullmatch(prefix)
            if date_match and date_match["year_sep"] not in (None, date_match["sep"]):
                return None
        if date_match is None:
            return None

        month, day = int(date_match["month"]), int(date_match["day"])
        if date_match["year"]:
            stamp = datetime.combine(date(int(date_match["year"]), month, day), clock)
            return stamp if stamp <= now else None
        date(2000, month, day)  # Validate in a leap year before looking backwards.
        for year in range(today.year, 0, -1):
            if (month, day) == (2, 29) and not isleap(year):
                continue
            stamp = datetime.combine(date(year, month, day), clock)
            if stamp <= now:
                return stamp
    except (OverflowError, ValueError):
        return None
    return None


def _on_row(top, bottom, box):
    overlap = min(bottom, box[3]) - max(top, box[1])
    return 2 * overlap >= min(bottom - top, box[3] - box[1])


def find_labels(boxes, width: int, now: datetime) -> list[tuple[int, datetime]]:
    """Find isolated, centered labels and return their bottom y coordinates.

    Reader supplies message-pane coordinates. The gray/panel kinds must be
    reserved for panel text as gray text on bubble backgrounds can look identical.
    All other OCR boxes can still disqualify a label on a crowded row.
    """
    if width <= 0:
        return []
    valid = sorted(
        (box for box in boxes if 0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3]),
        key=lambda box: box[0],
    )
    labels = []
    for box in valid:
        left, top, right, bottom, kind, _ = box
        if kind not in _LABEL_KINDS:
            continue
        height = bottom - top
        row = [other for other in valid if _on_row(top, bottom, other)]
        if row[0] is not box or len(row) > 2:
            continue
        if len(row) == 2:
            next_box = row[1]
            next_left, next_top, next_right, next_bottom, next_kind, _ = next_box
            next_height = next_bottom - next_top
            gap = next_left - right
            shorter = min(height, next_height)
            if (next_kind not in _LABEL_KINDS or not -shorter / 4 <= gap <= shorter
                    or max(height, next_height) > 1.5 * shorter):
                continue
            if any(other is not box and other is not next_box and _on_row(next_top, next_bottom, other)
                   for other in valid):
                continue
            right, bottom = max(right, next_right), max(bottom, next_bottom)
        if abs((left + right) / 2 - width / 2) > min(height, width * 0.04):
            continue
        stamp = parse_label(" ".join(item[5] for item in row), now)
        if stamp is not None:
            labels.append((bottom, stamp))
    return sorted(labels)
