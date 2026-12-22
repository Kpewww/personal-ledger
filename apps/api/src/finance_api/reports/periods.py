"""requirements.md §6：每周六 08:00 PT 出截至周五的 7 天，每月 1 日 08:00 PT 出上一个完整自然月。

定时任务每天调用一次；这里只按 PT 日期算出“最近一个已到期”的周期，错过某天的调用也能在之后补上 Plan。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..timeutil import PT, days_in_month

SATURDAY = 5


@dataclass(frozen=True)
class Period:
    kind: str  # weekly | monthly
    start: date
    end: date

    def api(self) -> dict:
        return {"from": self.start.isoformat(), "through": self.end.isoformat()}


def latest_weekly(today: date) -> Period:
    """最近一个已到 Plan 日（周六）的周报：上一个周六至周五。"""
    saturday = today - timedelta(days=(today.weekday() - SATURDAY) % 7)
    return Period("weekly", saturday - timedelta(days=7), saturday - timedelta(days=1))


def latest_monthly(today: date) -> Period:
    end = today.replace(day=1) - timedelta(days=1)
    return Period("monthly", end.replace(day=1), end)


def due_periods(today: date) -> list[Period]:
    return [latest_weekly(today), latest_monthly(today)]


def pt_today(now: datetime) -> date:
    return now.astimezone(PT).date()


def is_full_month(start: date, end: date) -> bool:
    return start.day == 1 and end.day == days_in_month(end.year, end.month) and (start.year, start.month) == (end.year, end.month)
