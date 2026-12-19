"""时间处理：A 股统一使用东八区，所有持久化时间带时区。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

CST = timezone(timedelta(hours=8))


def now_cst() -> datetime:
    return datetime.now(CST).replace(microsecond=0)


def parse_dt(value: Any) -> datetime:
    """解析常见时间格式；无时区的时间按东八区理解。"""
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip().replace("Z", "+00:00")
        if not s:
            raise ValueError("empty datetime")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            dt = None
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
                "%Y/%m/%d %H:%M:%S",
                "%Y/%m/%d %H:%M",
                "%Y-%m-%d",
                "%Y%m%d",
            ):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                raise
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt.astimezone(CST)


def iso(value: Any) -> str:
    return parse_dt(value).isoformat(timespec="seconds")


def hours_between(earlier: Any, later: Any) -> float:
    return (parse_dt(later) - parse_dt(earlier)).total_seconds() / 3600.0


def decay(age_hours: float, half_life_hours: float = 24.0) -> float:
    """指数衰减：半衰期默认 24 小时。"""
    if half_life_hours <= 0:
        return 1.0
    return 0.5 ** (max(0.0, age_hours) / half_life_hours)
