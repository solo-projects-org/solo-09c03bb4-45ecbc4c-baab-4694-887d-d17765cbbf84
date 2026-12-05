"""自然年日历工具：按自然年列全日期（含闰年 2 月 29 日）。"""
from __future__ import annotations

from datetime import date, timedelta


def is_leap(year: int) -> bool:
    return year % 400 == 0 or (year % 4 == 0 and year % 100 != 0)


def days_in_year(year: int) -> int:
    """自然年天数：平年 365，闰年 366。"""
    return 366 if is_leap(year) else 365


def year_dates(year: int) -> list[date]:
    """返回该自然年全部日期，顺序为 1 月 1 日到 12 月 31 日。"""
    start = date(year, 1, 1)
    return [start + timedelta(days=i) for i in range(days_in_year(year))]


def day_index_of(dates: list[date], target: date) -> int:
    """日期在全年序列中的 0 基下标；不存在则抛 ValueError。"""
    for i, d in enumerate(dates):
        if d == target:
            return i
    raise ValueError(f"{target.isoformat()} 不在该自然年日期序列中")
