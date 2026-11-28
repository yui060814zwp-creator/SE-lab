"""日志审计与经营统计测试：17 类日志、越权留痕、可见范围、统计口径。

REQ-019 要求"关键操作都必须留痕"，REQ-015 把统计口径写死；
两者都不是"页面算一算"，而是数据库层的聚合，所以这里直接断言落库结果。
"""

from __future__ import annotations

import json

import pytest

from domain.enums import (
    CUSTOMER_VISIBLE_LOGS,
    RIDER_VISIBLE_LOGS,
    LogType,
    OrderStatus,
    Role,
)
from domain.errors import Forbidden, ValidationError
from infrastructure import repositories as repo
from presentation.server import App, Request


def _scope(limit: int = 200) -> repo.LogScope:
    """日志查询范围。"""
    return repo.LogScope(limit=limit)


def test_all_seventeen_log_types_can_be_produced_by_real_operations(env) -> None:
    """用真实业务操作覆盖全部 17 类日志，任何一类漏写都会让这个用例失败。"""
    assert len(LogType) == 17

    # 登录（fixture 内完成）、下单、支付、接单、出餐、指派、取餐、送达
    order_no, _delivery_no = env.completed()
    # 配送失败
    fail_order, fail_delivery = env.picked()
    with env.session() as conn:
        env.services.delivery.fail(conn, env.rider, fail_delivery, "顾客拒收")
    # 拒单
    reject_order = env.paid_order()
    with env.session() as conn:
        env.services.order.reject(conn, env.merchant, reject_order, "打烊")
    # 取消 + 退款
    cancel_order = env.paid_order()
    with env.session() as conn:
        env.services.order.cancel(conn, env.customer, cancel_order)
    # 改价、上下架、售罄
    spec = env.spec_id("梅菜肉饼饭", "小份")
    dish = env.dish_id("梅菜肉饼饭")
    with env.session() as conn:
        env.services.catalog.save_spec(conn, env.merchant, spec, price="19.00")
        env.services.catalog.set_listed(conn, env.merchant, dish, False)
        env.services.catalog.save_spec(conn, env.merchant, spec, sold_out=True)
    # 账号停用
    extra = env.new_account("13700000009", Role.CUSTOMER, "待停用账号")
    with env.session() as conn:
        env.services.admin.disable_account(conn, env.admin, extra.id)
    # 越权尝试
    with env.session() as conn:
        with pytest.raises(Forbidden):
            env.services.catalog.set_listed(conn, env.customer, dish, True)

    produced = env.log_types()
    expected = {str(item) for item in LogType}
    assert produced == expected, f"缺少日志类型：{sorted(expected - produced)}"
    assert env.count("operation_logs") >= 17

    # 顺手核对几类日志确实指向了对应的业务对象
    assert len(env.logs(target_no=order_no, log_type="deliver")) == 1
    assert len(env.logs(target_no=fail_order, log_type="deliver_fail")) == 1
    assert len(env.logs(target_no=reject_order, log_type="reject")) == 1
    assert len(env.logs(target_no=cancel_order, log_type="cancel")) == 1
    assert len(env.logs(target_no=cancel_order, log_type="refund")) == 1
    assert len(env.logs(target_no=str(dish), log_type="list_toggle")) == 1
    assert len(env.logs(target_no=str(spec), log_type="sold_out")) == 1
    assert len(env.logs(target_no=str(extra.phone), log_type="account_disable")) == 1


def test_stock_only_update_writes_a_known_log_type(env) -> None:
    """需求：改库存也应落一条属于 17 类的日志（REQ-019）。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    with env.session() as conn:
        env.services.catalog.save_spec(conn, env.merchant, spec, stock=7)
    logs = env.logs(target_no=str(spec))
    assert logs, "改库存应当留痕"
    assert str(logs[-1]["log_type"]) in {str(item) for item in LogType}


def test_denied_write_is_logged_with_actor_and_action(env) -> None:
    """越权写菜品：抛 403 之前先写一条 permission_denied，记录是谁对什么动作被拒。"""
    dish = env.dish_id("梅菜肉饼饭")
    with env.session() as conn:
        with pytest.raises(Forbidden) as err:
            env.services.catalog.set_listed(conn, env.customer, dish, False)
    assert err.value.status == 403

    logs = env.logs(log_type="permission_denied", actor_id=env.customer.id)
    assert len(logs) == 1
    assert int(logs[0]["actor_id"]) == env.customer.id
    assert str(logs[0]["actor_role"]) == str(Role.CUSTOMER)
    assert str(logs[0]["target_type"]) == "action"
    payload = json.loads(logs[0]["after_json"])
    assert payload == {"action": "catalog_write", "result": "denied"}
    assert env.count("dishes", "id = ? AND listed = 1", (dish,)) == 1   # 数据没被改


def test_log_visibility_is_filtered_by_role(env) -> None:
    """管理员看全平台，商家看本店，顾客与骑手只看与自己相关且允许的类型。"""
    order_no, _delivery_no = env.completed()
    other = env.second_shop()
    env.clear_cart(env.customer2)
    env.add_to_cart(int(other["spec_id"]), 1, env.customer2)
    other_order = env.submit(customer=env.customer2).order_no
    env.pay(other_order, env.customer2)

    with env.session(write=False) as conn:
        customer_rows, customer_total = env.services.audit.query(conn, env.customer, _scope())
        merchant_rows, merchant_total = env.services.audit.query(conn, env.merchant, _scope())
        rider_rows, rider_total = env.services.audit.query(conn, env.rider, _scope())
        admin_rows, admin_total = env.services.audit.query(conn, env.admin, _scope())
        customer2_rows, customer2_total = env.services.audit.query(
            conn, env.customer2, _scope()
        )

    # 顾客：只能看到 5 类与自己相关的日志，看不到商家的接单/出餐/指派
    assert customer_total == len(customer_rows) > 0
    assert {str(row["log_type"]) for row in customer_rows} <= {
        str(item) for item in CUSTOMER_VISIBLE_LOGS
    }
    assert "accept" not in {str(row["log_type"]) for row in customer_rows}
    # 顾客可见的目标只有自己的订单号与自己的登录手机号
    assert {str(row["target_no"]) for row in customer_rows} <= {order_no, env.customer.phone}
    assert all(int(row["actor_id"]) == env.customer.id or str(row["target_no"]) == order_no
               for row in customer_rows)

    # 另一位顾客看不到别人的订单日志
    assert all(str(row["target_no"]) != order_no for row in customer2_rows)
    assert customer2_total == len(customer2_rows)

    # 商家：本店订单的日志都看得到，但看不到另一家店的订单
    assert merchant_total == len(merchant_rows) > customer_total
    assert all(str(row["target_no"]) != other_order for row in merchant_rows)
    merchant_types = {str(row["log_type"]) for row in merchant_rows}
    assert {"accept", "serve", "order_submit"} <= merchant_types

    # 骑手：只看配送相关的 5 类
    assert rider_total == len(rider_rows) > 0
    assert {str(row["log_type"]) for row in rider_rows} <= {
        str(item) for item in RIDER_VISIBLE_LOGS
    }
    assert {"assign", "pick", "deliver"} <= {str(row["log_type"]) for row in rider_rows}
    assert all(int(row["actor_id"]) == env.rider.id
               or str(row["target_no"]) == order_no for row in rider_rows)

    # 管理员：全量
    assert admin_total == len(admin_rows) == env.count("operation_logs")
    assert {str(row["target_no"]) for row in admin_rows} >= {order_no, other_order}


def test_deleting_logs_is_forbidden_and_leaves_trace(env) -> None:
    """日志只读：删除被拒并留一条 permission_denied，原日志一条不少。"""
    before = env.count("operation_logs")
    target = env.logs()[0]
    with env.session() as conn:
        with pytest.raises(Forbidden) as err:
            env.services.audit.forbid_delete(conn, env.admin, int(target["id"]))
    assert "只读" in err.value.message
    assert err.value.status == 403
    assert env.count("operation_logs") == before + 1
    trace = env.logs(log_type="permission_denied", actor_id=env.admin.id)
    assert len(trace) == 1
    assert str(trace[0]["target_type"]) == "log"
    assert str(trace[0]["target_no"]) == str(target["id"])
    assert json.loads(trace[0]["after_json"])["action"] == "delete_log"


def test_net_revenue_equals_paid_minus_refunded(env) -> None:
    """净营业额 = 支付成功金额 − 已退款金额；退款单成功的订单同时计入取消率。"""
    _completed_order, _ = env.completed(spec=("梅菜肉饼饭", "小份"))          # 21.00
    refunded_order = env.paid_order(spec=("酸梅汤", "中杯"), qty=2)          # 13.00
    with env.session() as conn:
        env.services.order.cancel(conn, env.customer, refunded_order)

    with env.session(write=False) as conn:
        stats = env.services.stats.shop_stats(conn, env.merchant, kind="day")

    assert stats.paid_cents == 2100 + 1300 == 3400
    assert stats.refund_cents == 1300
    assert stats.net_cents == 2100
    assert stats.paid_yuan == "34.00"
    assert stats.refund_yuan == "13.00"
    assert stats.net_yuan == "21.00"
    assert stats.order_total == 2
    assert stats.completed == 1
    assert stats.cancelled == 1                  # 已退款视为取消的后续状态
    assert stats.cancel_rate == 0.5
    assert stats.cancel_rate_text == "50.0%"
    assert stats.cutoff_text.endswith("12:00")
    assert len(stats.daily) == 1
    assert stats.daily[0]["amount_cents"] == 3400


def test_failed_refund_stays_cancelled_and_counts_as_revenue(env) -> None:
    """退款失败：订单停在已取消，退款金额为 0（钱没退出去），取消率照样统计。"""
    svc = env.failing_refund_service()
    _completed_order, _ = env.completed()
    refund_failed_order = env.paid_order(spec=("梅菜肉饼饭", "小份"))
    with env.session() as conn:
        result = svc.order.cancel(conn, env.customer, refund_failed_order)
    assert result["refund_status"] == "failed"
    assert env.order_row(refund_failed_order)["status"] == str(OrderStatus.CANCELLED)

    with env.session(write=False) as conn:
        stats = svc.stats.shop_stats(conn, env.merchant, kind="day")
    assert stats.refund_cents == 0
    assert stats.paid_cents == 2100 + 2100
    assert stats.net_cents == stats.paid_cents
    assert stats.order_total == 2
    assert stats.cancelled == 1
    assert stats.cancel_rate == 0.5


def test_sales_rank_uses_order_item_snapshot(env) -> None:
    """销量排行按订单明细快照聚合，改菜名不影响历史排行。"""
    env.completed(spec=("手工水饺", "12 只"), qty=3)      # 36.00
    env.completed(spec=("酸梅汤", "中杯"), qty=2)         # 10.00
    dish = env.dish_id("手工水饺")
    with env.session() as conn:
        env.services.catalog.update_dish(
            conn, env.merchant, dish, name="改名后的水饺", intro="改简介",
            category_id=env.category_id("小吃"),
        )
    with env.session(write=False) as conn:
        stats = env.services.stats.shop_stats(conn, env.merchant, kind="day")
    assert stats.top_dishes[0] == {"name": "手工水饺", "qty": 3, "amount": "36.00"}
    assert stats.top_dishes[1] == {"name": "酸梅汤", "qty": 2, "amount": "10.00"}


def test_avg_accept_and_delivery_durations(env) -> None:
    """平均接单时长 = 接单 − 支付；平均配送时长 = 送达 − 骑手接单。"""
    order_no = env.paid_order()
    env.clock.advance(seconds=90)
    env.accept(order_no)
    delivery_no = env.serve(order_no)
    env.clock.advance(seconds=30)               # 出餐后 30 秒骑手接单
    env.grab(delivery_no)
    env.clock.advance(seconds=240)              # 再 4 分钟送达
    env.pick(delivery_no)
    env.deliver(delivery_no)

    with env.session(write=False) as conn:
        stats = env.services.stats.shop_stats(conn, env.merchant, kind="day")
    assert stats.avg_accept_seconds == pytest.approx(90, abs=0.5)
    assert stats.avg_delivery_seconds == pytest.approx(240, abs=0.5)
    assert stats.accept_text == "1 分 30 秒"
    assert stats.delivery_text == "4 分 0 秒"


def test_refund_is_counted_on_the_day_it_happened(env) -> None:
    """退款按退款发生时间计入，不回改历史日的营业额。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"))
    day1 = env.clock.now().astimezone().date().isoformat()
    order_total = int(env.order_row(order_no)["total_cents"])

    env.clock.advance(days=1)
    day2 = env.clock.now().astimezone().date().isoformat()
    with env.session() as conn:
        env.services.order.cancel(conn, env.customer, order_no)

    with env.session(write=False) as conn:
        first = env.services.stats.shop_stats(conn, env.merchant,
                                              start_text=day1, end_text=day1)
        second = env.services.stats.shop_stats(conn, env.merchant,
                                               start_text=day2, end_text=day2)
    assert (first.paid_cents, first.refund_cents, first.net_cents) == (order_total, 0, order_total)
    assert (second.paid_cents, second.refund_cents, second.net_cents) == (0, order_total,
                                                                          -order_total)
    assert first.period.label == f"{day1} 至 {day1}"


def test_closed_unpaid_order_is_excluded_from_order_count(env) -> None:
    """未支付被关闭的订单不计入订单量，也不产生支付金额。"""
    env.unpaid_order()
    env.clock.advance(seconds=16 * 60)
    with env.session() as conn:
        assert env.services.order.close_unpaid_orders(conn) == 1
    with env.session(write=False) as conn:
        stats = env.services.stats.shop_stats(conn, env.merchant, kind="day")
    assert stats.order_total == 0
    assert stats.paid_cents == 0
    assert stats.completed == 0
    assert stats.cancelled == 0
    assert stats.cancel_rate == 0.0


def test_stats_period_rules(env) -> None:
    """自定义区间不能超过 90 天；只有管理员能看全平台统计。"""
    with pytest.raises(ValidationError) as err:
        env.services.stats.resolve_period(start_text="2026-01-01", end_text="2026-06-01")
    assert "90 天" in err.value.message

    with pytest.raises(ValidationError):
        env.services.stats.resolve_period(kind="custom")

    with pytest.raises(Forbidden):
        with env.session(write=False) as conn:
            env.services.stats.platform_stats(conn, env.customer)

    with env.session(write=False) as conn:
        platform = env.services.stats.platform_stats(conn, env.admin, kind="day")
    assert platform.order_total == 0

    week = env.services.stats.resolve_period(kind="week")
    assert week.start <= week.end


def test_stats_requires_shop_for_admin(env) -> None:
    """管理员看单店统计必须指定店铺；商家不能看别人的店。"""
    with pytest.raises(ValidationError) as err:
        with env.session(write=False) as conn:
            env.services.stats.shop_stats(conn, env.admin)
    assert "选择" in err.value.message

    other = env.second_shop()
    with pytest.raises(Forbidden):
        with env.session(write=False) as conn:
            env.services.stats.shop_stats(conn, env.merchant, shop_id=int(other["shop_id"]))


def test_web_entry_point_keeps_permission_denied_log(env) -> None:
    """需求：通过 Web 入口尝试越权时，日志应能在库里查到（REQ-019）。"""

    app = App(env.services)
    dish = env.dish_id("梅菜肉饼饭")
    before = len(env.logs(log_type="permission_denied"))
    request = Request(
        method="POST",
        path=f"/merchant/dish/{dish}/listed",
        query={},
        form={"listed": "0"},
        cookies={"campus_bite_session": env.tokens[env.customer.phone]},
        ip="127.0.0.1",
    )
    response = app.dispatch(request)
    assert response.status == 403
    after = env.logs(log_type="permission_denied")
    assert len(after) == before + 1
