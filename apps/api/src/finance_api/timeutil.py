"""PT 时区、入账日和期间计算。"""
import calendar
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
_HAS_TZ = re.compile(r"([Zz]|[+-]\d{2}:\d{2})$")


def posted_date(posted_at: str | None, posted_on: str | None) -> date | None:
    """带明确时区的入账时间先换成 PT 日期；只有日期则保留原日；都没有返回 None。"""
    if posted_at and _HAS_TZ.search(posted_at):
        return datetime.fromisoformat(posted_at.replace("z", "Z")).astimezone(PT).date()
    if posted_on:
        return date.fromisoformat(posted_on)
    if posted_at:  # 没有时区的时间点只能信任日期部分
        return date.fromisoformat(posted_at[:10])
    return None


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def month_start(d: date) -> date:
    return d.replace(day=1)


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def daterange(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def last_complete_pt_day(now: datetime) -> date:
    """默认报告截止到最近一个完整的 PT 自然日。"""
    return now.astimezone(PT).date() - timedelta(days=1)
