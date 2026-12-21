"""Serializable query periods, resolved only against the Shanghai business clock."""

import re
from datetime import date, datetime, time, timedelta

from ops.read_intent import PERIODS, number


CHINA_OFFSET = timedelta(hours=8)
LABELS = {
    "today": "今天",
    "yesterday": "昨天",
    "month": "本月",
    "last_month": "上月",
    "week": "本周",
    "last_week": "上周",
}
NUMBER = r"[0-9一二两三四五六七八九十百]+"
CALENDAR_DATE = r"(?:\d{4}[-/年])?\d{1,2}[-/月]\d{1,2}[日号]?"
RANGE = re.compile(
    rf"(?:从)?(?P<start>{CALENDAR_DATE})\s*(?:到|至|~|～|—)\s*(?P<end>{CALENDAR_DATE}|\d{{1,2}}[日号])"
)
ROLLING = re.compile(
    rf"(?:(?:最近|近|过去)(?:的)?\s*({NUMBER})\s*(?:个)?(天|日|周|星期|礼拜)|({NUMBER})\s*(天|周)内)"
)
WEEK = re.compile(r"(?:上(?:一)?|本|这(?:一)?)(?:周|星期|礼拜)|(?:本)?(?:周|星期|礼拜)一\s*(?:到|至)\s*(?:今天|今日|现在)")
SINGLE_DAY = re.compile(
    r"(?<!去年)(?<!前年)(?<![\d月])(?:今年|(?P<year>\d{4})[-/年])?(?P<month>\d{1,2})(?:月(?P<day>\d{1,2})[日号]|[-/](?P<iso_day>\d{1,2})(?!\d))"
)
UNSUPPORTED = re.compile(
    rf"(?:最近|近|过去)\s*{NUMBER}\s*(?:个?月|年)|下(?:周|月)|季度|今年|去年|前年|\d{{4}}年"
)
EMPTY = re.compile(
    r"(?:那(?:么)?|换成|换到|只看|改为|改查|查|看|的|呢|吧|[。？！?！!，,\s])*"
)
PERIOD_REVISION = re.compile(r"^(?:我(?:说|指|问)的是|我的意思是|改(?:看|查|成|算)|应(?:该)?是|是)\s*(.+)$")


def _match(text):
    if match := RANGE.search(text):
        values = [
            re.sub(r"[年月日号/]", "-", match[key]).strip("-")
            for key in ("start", "end")
        ]
        return "range:" + "/".join(values), match
    if match := SINGLE_DAY.search(text):
        day = "-".join(filter(None, (match["year"], match["month"], match["day"] or match["iso_day"])))
        return "range:" + day + "/" + day, match
    if match := ROLLING.search(text):
        raw, unit = match.group(1, 2) if match[1] else match.group(3, 4)
        try:
            count = number(raw)
        except ValueError:
            count = 0
        days = count * (1 if unit in ("天", "日") else 7)
        return f"rolling:{days}", match
    if match := WEEK.search(text):
        return ("last_week" if match[0].startswith("上") else "week"), match
    for key, pattern in PERIODS:
        if match := re.search(pattern, text):
            return key, match
    return None, None


def parse_period(text):
    return _match(text)[0]


def mentioned_periods(text):
    found = []
    while text:
        candidates = []
        for pattern in (RANGE, SINGLE_DAY, ROLLING, WEEK, *(p for _, p in PERIODS)):
            if match := re.search(pattern, text):
                candidates.append(match)
        if not candidates:
            break
        first = min(candidates, key=lambda match: (match.start(), -len(match[0])))
        period = parse_period(first[0])
        if period and period not in found:
            found.append(period)
        text = text[first.end() :]
    return found


def only_period(text):
    period, match = _match(text)
    if match and EMPTY.fullmatch(text[: match.start()] + text[match.end() :]):
        return period
    return None


def corrected_period(text):
    for clause in re.split(r"[，,。；]+", text):
        if (match := PERIOD_REVISION.fullmatch(clause.strip())) and (period := only_period(match[1])):
            return period
    return None


def extended(period):
    return bool(period and period not in ("today", "yesterday", "month", "last_month"))


def _date(value, fallback):
    parts = [int(part) for part in value.split("-")]
    if len(parts) == 1:
        return fallback.replace(day=parts[0])
    if len(parts) == 2:
        return date(fallback.year, *parts)
    return date(*parts)


def bounds(now, period):
    if not period:
        return None
    local = now + CHINA_OFFSET
    day = local.date()
    end_now = now + timedelta(microseconds=1)
    if period.startswith("rolling:"):
        _, value, *variant = period.split(":")
        days = int(value)
        if not 1 <= days <= 366:
            raise ValueError("请指定 1 至 366 天的滚动期间。")
        start = now - timedelta(days=days)
        return (start - timedelta(days=days), start) if variant else (start, end_now)
    if period.startswith("range:"):
        a, b = period.removeprefix("range:").split("/")
        try:
            start = _date(a, day)
            last = _date(b, start)
        except ValueError as exc:
            raise ValueError("请核对日期区间中的日期。") from exc
        if last < start:
            raise ValueError("结束日期应在开始日期之后或同一天。")
        end = last + timedelta(days=1)
    elif period in ("week", "last_week"):
        start = day - timedelta(
            days=day.weekday() + (7 if period == "last_week" else 0)
        )
        end = start + timedelta(days=7)
    elif period in ("month", "last_month"):
        first = day.replace(day=1)
        start, end = (
            ((first - timedelta(days=1)).replace(day=1), first)
            if period == "last_month"
            else (first, (first + timedelta(days=32)).replace(day=1))
        )
    elif period in ("today", "yesterday"):
        start = day - timedelta(days=period == "yesterday")
        end = start + timedelta(days=1)
    else:
        raise ValueError("时间范围无效。")
    start_at, end_at = (
        datetime.combine(value, time.min) - CHINA_OFFSET for value in (start, end)
    )
    if period == "week" or period.startswith("range:") and start <= day:
        end_at = min(end_at, end_now)
    return start_at, end_at


def label(period):
    if not period:
        return ""
    if period.startswith("rolling:"):
        _, days, *variant = period.split(":")
        return f"{'前一段' if variant else '最近'} {days} 天"
    if period.startswith("range:"):
        start, end = period.split(":", 1)[1].split("/")

        def display(value):
            parts = [int(piece) for piece in value.split("-")]
            if len(parts) == 1:
                return f"{parts[0]}日"
            prefix = f"{parts[0]}年" if len(parts) == 3 else ""
            return f"{prefix}{parts[-2]}月{parts[-1]}日"

        return display(start) if start == end else f"{display(start)}至{display(end)}"
    return LABELS.get(period, "")


def describe(window):
    start, end = (value + CHINA_OFFSET for value in window)
    end_display = end - timedelta(microseconds=1) if end.time() == time.min else end
    return f"北京时间 {start:%Y-%m-%d %H:%M} 至 {end_display:%Y-%m-%d %H:%M}"


def preceding(period):
    if period and period.startswith("rolling:") and period.count(":") == 1:
        return period + ":previous"
    return {"week": "last_week", "month": "last_month", "today": "yesterday"}.get(
        period
    )
