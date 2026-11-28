"""时钟与时间格式化。

领域里所有"超时"判断都必须可注入时钟，否则 15 分钟、5 分钟、3 分钟这些
规则只能靠真实等待来验证。生产用 SystemClock，测试用 FixedClock 直接拨表。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

TZ_CN = timezone(timedelta(hours=8))


class Clock:
    """系统时钟（UTC）。"""

    def now(self) -> datetime:
        """当前时间。"""
        return datetime.now(timezone.utc)


class FixedClock(Clock):
    """可拨动的测试时钟。"""

    def __init__(self, moment: datetime | None = None) -> None:
        self._moment = moment or datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        """返回当前被设定的时间。"""
        return self._moment

    def advance(self, seconds: float = 0, **kwargs: float) -> datetime:
        """向前拨动时间：advance(minutes=3) 或 advance(seconds=90)。"""
        self._moment = self._moment + timedelta(seconds=seconds, **kwargs)
        return self._moment

    def set(self, moment: datetime) -> None:
        """直接设定时间。"""
        self._moment = moment


def to_db(moment: datetime) -> str:
    """统一存 UTC ISO 秒级字符串，避免时区混用导致排序错乱。"""
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_db(text: str | None) -> datetime | None:
    """解析库内的时间字符串。"""
    if not text:
        return None
    return datetime.fromisoformat(text)


def local_text(text: str | None) -> str:
    """把库内 UTC 时间格式化为北京时间，供界面展示。"""
    moment = parse_db(text)
    if moment is None:
        return "—"
    return moment.astimezone(TZ_CN).strftime("%m-%d %H:%M")


def local_full(text: str | None) -> str:
    """带年份的完整时间。"""
    moment = parse_db(text)
    if moment is None:
        return "—"
    return moment.astimezone(TZ_CN).strftime("%Y-%m-%d %H:%M")


def seconds_between(start: str | None, end: datetime) -> float:
    """两个时间点之间的秒数，起点为空时返回 0。"""
    moment = parse_db(start)
    if moment is None:
        return 0.0
    return max((end - moment).total_seconds(), 0.0)


def countdown_text(deadline_seconds: float) -> str:
    """把剩余秒数格式化为"4 分 32 秒"。"""
    total = int(max(deadline_seconds, 0))
    return f"{total // 60} 分 {total % 60} 秒"
