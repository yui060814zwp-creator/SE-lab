"""演示主流程：用真实业务代码跑出一周的订单，供统计页与截图使用。

不直接往表里插"看起来像订单"的假数据，而是把时钟拨到过去，
依次调用下单、支付回调、接单、出餐、抢单、取餐、送达——这样统计页上的
每个数字都能被状态流水与操作日志解释。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import TZ_CN, FixedClock

SLOT_HOURS = (11, 17)


def _account(conn: sqlite3.Connection, phone: str) -> Account:
    """按手机号取账号。"""
    row = repo.account_by_phone(conn, phone)
    if row is None:
        raise RuntimeError(f"演示账号不存在：{phone}")
    return Account.from_row(row)


def seed_history(services, days: int = 6) -> int:
    """在最近 days 天内跑出若干完整订单，返回生成的订单数。"""
    original_clock = services.ctx.clock
    scratch = FixedClock()
    services.ctx.clock = scratch
    created = 0
    try:
        with services.session() as conn:
            customer = _account(conn, "13900000002")
            rider = _account(conn, "13900000004")
            rider2 = _account(conn, "13900000005")
            shop_row = repo.shops_all(conn)[0]
            specs = repo.many(
                conn,
                "SELECT sp.id FROM specs sp JOIN dishes d ON d.id = sp.dish_id"
                " WHERE d.shop_id = ? AND d.listed = 1 ORDER BY sp.id",
                (int(shop_row["id"]),),
            )
            address = repo.many(
                conn, "SELECT * FROM addresses WHERE customer_id = ? AND is_default = 1",
                (customer.id,),
            )
            if not specs or not address:
                return 0
            for day in range(days, 0, -1):
                for slot, hour in enumerate(SLOT_HOURS):
                    moment = datetime.now(TZ_CN) - timedelta(days=day)
                    scratch.set(moment.replace(hour=hour, minute=5 + day, second=0,
                                               microsecond=0))
                    services.cart.clear(conn, customer)
                    pick = specs[(day + slot) % len(specs)]
                    services.cart.add(conn, customer, int(pick["id"]), 1)
                    extra = specs[(day + slot + 2) % len(specs)]
                    services.cart.add(conn, customer, int(extra["id"]), 2)
                    _run_one_order(
                        services, conn, customer, int(address[0]["id"]),
                        rider if slot == 0 else rider2, scratch, day, slot,
                    )
                    created += 1
    finally:
        services.ctx.clock = original_clock
    return created


def _run_one_order(services, conn, customer: Account, address_id: int, rider: Account,
                   clock: FixedClock, day: int, slot: int) -> str:
    """跑通一笔订单的全部状态，返回订单号。"""
    result = services.order.submit(
        conn, customer, idempotency_key=f"seed-{day}-{slot}",
        address_id=address_id, remark="少放辣",
    )
    order_no = result.order_no
    services.payment.sandbox_pay(conn, customer, order_no)
    merchant = _account(conn, "13900000001")
    clock.advance(seconds=35 + day * 7)
    services.fulfillment.accept(conn, merchant, order_no)
    clock.advance(minutes=9 + slot * 3)
    served = services.fulfillment.serve(conn, merchant, order_no)
    delivery_no = served["delivery_no"]
    clock.advance(minutes=2 + slot)
    services.delivery.grab(conn, rider, delivery_no)
    clock.advance(minutes=4)
    delivery = repo.delivery_by_no(conn, delivery_no)
    services.delivery.pick(conn, rider, delivery_no,
                           str(delivery["pick_code"]) if delivery else "")
    clock.advance(minutes=12 + slot * 5)
    services.delivery.deliver(conn, rider, delivery_no)
    clock.advance(minutes=1)
    return order_no


def seed_cancelled_order(services) -> str:
    """跑一笔"商家拒单 → 退款"的订单，让统计里出现退款与取消。"""
    original_clock = services.ctx.clock
    scratch = FixedClock()
    services.ctx.clock = scratch
    try:
        with services.session() as conn:
            customer = _account(conn, "13900000003")
            merchant = _account(conn, "13900000001")
            address = repo.many(
                conn, "SELECT * FROM addresses WHERE customer_id = ?", (customer.id,)
            )
            specs = repo.many(conn, "SELECT id FROM specs ORDER BY id LIMIT 3")
            scratch.set(datetime.now(TZ_CN).replace(hour=12, minute=30, second=0,
                                                    microsecond=0))
            services.cart.add(conn, customer, int(specs[0]["id"]), 1)
            result = services.order.submit(
                conn, customer, idempotency_key="seed-reject",
                address_id=int(address[0]["id"]),
            )
            services.payment.sandbox_pay(conn, customer, result.order_no)
            scratch.advance(seconds=90)
            services.order.reject(conn, merchant, result.order_no, "缺货")
            return result.order_no
    finally:
        services.ctx.clock = original_clock
