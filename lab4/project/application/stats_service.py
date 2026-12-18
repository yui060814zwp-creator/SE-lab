"""M9 查询与统计：口径固定的经营指标与"数据截止时间"。

REQ-015 把口径写死了，这里逐条落实：
净营业额 = 支付成功金额 − 已退款金额；订单量按创建时间归集且不含未支付关闭单；
平均接单时长 = 接单时间 − 支付时间；平均配送时长 = 送达时间 − 骑手接单时间；
退款按退款发生时间计入对应时段，不回改历史营业额。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from application.base import BaseService
from application.dates import day_bounds, ensure_range, last_days, parse_date, period_bounds
from domain.enums import Role
from domain.errors import Forbidden, ValidationError
from domain.models import Account
from domain.money import yuan
from infrastructure import repositories as repo
from infrastructure.clock import TZ_CN, to_db


def format_duration(seconds: float) -> str:
    """秒数格式化为"2 分 18 秒"，无数据返回破折号。"""
    if not seconds or seconds <= 0:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"{total} 秒"
    return f"{total // 60} 分 {total % 60} 秒"


@dataclass
class Period:
    """统计区间（自然日闭区间 + 中文标签）。"""

    start: date
    end: date
    label: str


@dataclass
class StatsResult:
    """商家或平台的一组统计结果。"""

    period: Period
    start_utc: str
    end_utc: str
    paid_cents: int = 0
    refund_cents: int = 0
    net_cents: int = 0
    order_total: int = 0
    completed: int = 0
    cancelled: int = 0
    cancel_rate: float = 0.0
    avg_accept_seconds: float = 0.0
    avg_delivery_seconds: float = 0.0
    top_dishes: list[dict[str, Any]] = field(default_factory=list)
    daily: list[dict[str, Any]] = field(default_factory=list)
    fail_reasons: list[dict[str, Any]] = field(default_factory=list)
    cutoff_text: str = ""

    @property
    def paid_yuan(self) -> str:
        """支付成功金额（元）。"""
        return yuan(self.paid_cents)

    @property
    def refund_yuan(self) -> str:
        """退款金额（元）。"""
        return yuan(self.refund_cents)

    @property
    def net_yuan(self) -> str:
        """净营业额（元）。"""
        return yuan(self.net_cents)

    @property
    def accept_text(self) -> str:
        """平均接单时长。"""
        return format_duration(self.avg_accept_seconds)

    @property
    def delivery_text(self) -> str:
        """平均配送时长。"""
        return format_duration(self.avg_delivery_seconds)

    @property
    def cancel_rate_text(self) -> str:
        """取消率。"""
        return f"{self.cancel_rate * 100:.1f}%"


class StatsService(BaseService):
    """统计服务。"""

    def resolve_period(self, kind: str = "week", start_text: str = "",
                       end_text: str = "") -> Period:
        """解析统计区间：今日／本周／本月／自定义，自定义不超过 90 天。"""
        now = self.clock.now()
        if start_text and end_text:
            start = parse_date(start_text, "开始日期")
            end = parse_date(end_text, "结束日期")
            ensure_range(start, end, self.settings.query_max_days)
            return Period(start, end, f"{start.isoformat()} 至 {end.isoformat()}")
        if kind == "custom":
            raise ValidationError("自定义区间需要同时提供开始与结束日期")
        if kind == "day":
            start, end, label = period_bounds("day", now)
            return Period(start, end, label)
        if kind == "month":
            start, end, label = period_bounds("month", now)
            return Period(start, end, label)
        if kind == "last7":
            start, end, label = last_days(now, 7)
            return Period(start, end, label)
        start, end, label = period_bounds("week", now)
        return Period(start, end, label)

    def _cutoff(self) -> tuple[str, str]:
        """数据截止时间：按小时取整，避免"刚下的单没算进去"的误解。"""
        now = self.clock.now().astimezone(TZ_CN)
        cutoff = now.replace(minute=0, second=0, microsecond=0)
        return cutoff.strftime("%m-%d %H:%M"), to_db(cutoff)

    def shop_stats(self, conn: sqlite3.Connection, account: Account, *,
                   shop_id: int | None = None, kind: str = "week",
                   start_text: str = "", end_text: str = "") -> StatsResult:
        """商家经营统计；管理员可传 shop_id 查看指定店铺。"""
        if account.role == Role.MERCHANT:
            shop = self.services.shop.resolve(conn, account, shop_id)
            target_id = shop.id
        elif account.role == Role.ADMIN:
            target_id = shop_id
            if target_id is None:
                raise ValidationError("请先选择要查看的店铺")
        else:
            raise Forbidden("只有商家或管理员可以查看经营统计")
        return self._stats(conn, target_id, self.resolve_period(kind, start_text, end_text))

    def platform_stats(self, conn: sqlite3.Connection, account: Account, *,
                       kind: str = "week", start_text: str = "",
                       end_text: str = "") -> StatsResult:
        """全平台统计。"""
        if account.role != Role.ADMIN:
            raise Forbidden("只有平台管理员可以查看全平台统计")
        return self._stats(conn, None, self.resolve_period(kind, start_text, end_text))

    def _stats(self, conn: sqlite3.Connection, shop_id: int | None,
               period: Period) -> StatsResult:
        """按固定口径汇总。"""
        start_utc, end_utc = day_bounds(period.start, period.end)
        paid, refunded = repo.stats_revenue(conn, shop_id, start_utc, end_utc)
        counts = repo.stats_order_count(conn, shop_id, start_utc, end_utc)
        total = counts.get("total", 0)
        # 取消口径：已取消 + 已退款（退款成功是取消的后续状态），退款失败仍停在已取消
        cancelled = counts.get("cancelled", 0) + counts.get("refunded", 0)
        cutoff_text, _ = self._cutoff()
        result = StatsResult(
            period=period,
            start_utc=start_utc,
            end_utc=end_utc,
            paid_cents=paid,
            refund_cents=refunded,
            net_cents=paid - refunded,
            order_total=total,
            completed=counts.get("completed", 0),
            cancelled=cancelled,
            cancel_rate=(cancelled / total) if total else 0.0,
            avg_accept_seconds=repo.stats_avg_accept_seconds(conn, shop_id,
                                                             start_utc, end_utc),
            avg_delivery_seconds=repo.stats_avg_delivery_seconds(conn, shop_id,
                                                                 start_utc, end_utc),
            cutoff_text=cutoff_text,
        )
        result.top_dishes = [
            {"name": row["dish_name"], "qty": int(row["qty"]),
             "amount": yuan(int(row["amount"] or 0))}
            for row in repo.stats_sales_rank(conn, shop_id, start_utc, end_utc)
        ]
        result.fail_reasons = [
            {"reason": row["fail_reason"], "count": int(row["cnt"])}
            for row in repo.stats_fail_reasons(conn, shop_id, start_utc, end_utc)
        ]
        result.daily = self._daily(conn, shop_id, period)
        return result

    def _daily(self, conn: sqlite3.Connection, shop_id: int | None,
               period: Period) -> list[dict[str, Any]]:
        """按日成交额，补齐没有数据的日期，柱状图不出现空缺。"""
        start_utc, end_utc = day_bounds(period.start, period.end)
        rows = repo.stats_daily_amount(conn, shop_id, start_utc, end_utc)
        by_day = {str(row["day"]): int(row["amount"] or 0) for row in rows}
        days: list[dict[str, Any]] = []
        cursor = period.start
        while cursor <= period.end:
            key = cursor.isoformat()
            amount = by_day.get(key, 0)
            days.append({"day": key[5:], "amount_cents": amount,
                         "amount": yuan(amount)})
            cursor += timedelta(days=1)
        return days

    def platform_shops(self, conn: sqlite3.Connection, account: Account,
                       period: Period) -> list[dict[str, Any]]:
        """管理员按店铺汇总。"""
        if account.role != Role.ADMIN:
            raise Forbidden("只有平台管理员可以查看全平台统计")
        start_utc, end_utc = day_bounds(period.start, period.end)
        result: list[dict[str, Any]] = []
        for row in repo.shops_all(conn):
            paid, refunded = repo.stats_revenue(conn, int(row["id"]), start_utc, end_utc)
            counts = repo.stats_order_count(conn, int(row["id"]), start_utc, end_utc)
            result.append({
                "shop": row,
                "net_yuan": yuan(paid - refunded),
                "orders": counts.get("total", 0),
                "cancelled": counts.get("cancelled", 0),
            })
        return result

    def today_snapshot(self, conn: sqlite3.Connection, shop_id: int | None) -> dict[str, Any]:
        """今日快照，工作台与管理端首屏使用。"""
        now = self.clock.now()
        period = Period(now.astimezone(TZ_CN).date(), now.astimezone(TZ_CN).date(),
                        "今日")
        stats = self._stats(conn, shop_id, period)
        return {
            "paid_yuan": stats.paid_yuan,
            "net_yuan": stats.net_yuan,
            "refund_yuan": stats.refund_yuan,
            "orders": stats.order_total,
            "cancelled": stats.cancelled,
            "cutoff": stats.cutoff_text,
            "period": stats.period.label,
        }

    @staticmethod
    def format_duration(seconds: float) -> str:
        """对外暴露的时长格式化。"""
        return format_duration(seconds)

    @staticmethod
    def now_text(moment: datetime) -> str:
        """给界面用的时间文本。"""
        return moment.astimezone(TZ_CN).strftime("%Y-%m-%d %H:%M")
