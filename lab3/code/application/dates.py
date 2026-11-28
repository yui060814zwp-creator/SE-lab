"""日期区间换算：界面上按北京时间选日期，库里按 UTC 比较。

REQ-015 要求按日、周、月与自定义时间段统计，REQ-012 要求时间范围不超过 90 天，
因此"把用户输入的日期变成 [start, end) 的 UTC 边界"只有这一处实现。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from domain.errors import ValidationError
from infrastructure.clock import TZ_CN, to_db


def parse_date(text: str, field: str = "日期") -> date:
    """解析 YYYY-MM-DD。"""
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").date()
    except (AttributeError, ValueError) as exc:
        raise ValidationError(f"{field}格式应为 YYYY-MM-DD") from exc


def day_bounds(start: date, end: date) -> tuple[str, str]:
    """把自然日闭区间转成 [start 00:00, end+1 00:00) 的 UTC 字符串。"""
    if end < start:
        raise ValidationError("结束日期不能早于开始日期")
    start_dt = datetime.combine(start, time.min, tzinfo=TZ_CN)
    end_dt = datetime.combine(end + timedelta(days=1), time.min, tzinfo=TZ_CN)
    return to_db(start_dt), to_db(end_dt)


def ensure_range(start: date, end: date, max_days: int = 90) -> None:
    """超过 90 天的查询提示缩小范围（REQ-012 异常情况 2）。"""
    if (end - start).days + 1 > max_days:
        raise ValidationError(f"查询区间不能超过 {max_days} 天，请缩小时间范围")


def period_bounds(kind: str, now: datetime) -> tuple[date, date, str]:
    """按日／周／月取当前周期，返回（起, 止, 中文标签）。"""
    today = now.astimezone(TZ_CN).date()
    if kind == "week":
        start = today - timedelta(days=today.weekday())
        return start, today, f"本周 {start.isoformat()} 至 {today.isoformat()}"
    if kind == "month":
        start = today.replace(day=1)
        return start, today, f"本月 {start.isoformat()} 至 {today.isoformat()}"
    return today, today, f"今日 {today.isoformat()}"


def last_days(now: datetime, days: int = 7) -> tuple[date, date, str]:
    """最近 N 天（含今天），用于统计页默认区间与柱状图。"""
    today = now.astimezone(TZ_CN).date()
    start = today - timedelta(days=days - 1)
    return start, today, f"近 {days} 天 {start.isoformat()} 至 {today.isoformat()}"
