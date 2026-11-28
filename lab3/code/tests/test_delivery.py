"""配送服务测试：指派与抢单、并发裁决、取餐码、送达、配送失败、改自取与超时提醒。

并发抢单是 REQ-009 的核心：两个骑手同时抢，只有一条 CAS 能改到行，
另一个必须拿到 409，而不是重复占用或把人写成两个人。
"""

from __future__ import annotations

import json
import threading

import pytest

from domain.enums import DeliveryStatus, OrderStatus
from domain.errors import Conflict, Forbidden, NotFound, ValidationError


def test_assign_binds_rider_and_starts_delivery(env) -> None:
    """商家指派：配送单绑定骑手并记接单时间，订单同时进入配送中。"""
    order_no, delivery_no = env.deliverable()
    with env.session() as conn:
        result = env.services.delivery.assign(conn, env.merchant, delivery_no, env.rider.id)
    assert result["result"] == "assigned"
    assert result["order_status"] == str(OrderStatus.DELIVERING)

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.ASSIGNED)
    assert int(delivery["rider_id"]) == env.rider.id
    assert delivery["assigned_at"] is not None
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)
    logs = env.logs(target_no=order_no, log_type="assign")
    assert len(logs) == 1
    payload = json.loads(logs[0]["after_json"])
    assert payload["rider"] == "王骑手"
    assert payload["delivery_no"] == delivery_no
    assert len(env.notifications(env.rider.id, "有新的配送任务")) == 1


def test_grab_takes_delivery_from_pool(env) -> None:
    """抢单池对骑手可见，抢到后配送单离开池子。"""
    order_no, delivery_no = env.deliverable()
    with env.session(write=False) as conn:
        pool = [str(row["delivery_no"]) for row in env.services.delivery.pool(conn, env.rider)]
    assert pool == [delivery_no]

    assert env.grab(delivery_no)["result"] == "assigned"
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.ASSIGNED)
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)
    with env.session(write=False) as conn:
        assert env.services.delivery.pool(conn, env.rider) == []


def test_two_riders_grabbing_one_delivery_only_one_wins(env) -> None:
    """两个骑手并发抢同一单：恰好一个成功，另一个拿到 409，配送单只属于一个人。"""
    order_no, delivery_no = env.deliverable()
    results: list[tuple[int, str, int | None]] = []
    barrier = threading.Barrier(2)
    lock = threading.Lock()

    def grab(account) -> None:
        barrier.wait(timeout=5)
        try:
            with env.session() as conn:
                out = env.services.delivery.grab(conn, account, delivery_no)
            outcome = ("ok", out["result"], None)
        except Conflict as exc:
            outcome = ("conflict", str(exc.message), exc.status)
        with lock:
            results.append((account.id, *outcome))

    threads = [threading.Thread(target=grab, args=(env.rider,)),
               threading.Thread(target=grab, args=(env.rider2,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(results) == 2

    winners = [item for item in results if item[1] == "ok"]
    losers = [item for item in results if item[1] == "conflict"]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0][3] == 409
    assert losers[0][2] == "该单已被接走"

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.ASSIGNED)
    assert int(delivery["rider_id"]) == winners[0][0]
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)
    assert len(env.logs(target_no=order_no, log_type="assign")) == 1


def test_grab_twice_by_same_rider_is_idempotent(env) -> None:
    """同一骑手重复抢单按幂等处理：不重复改状态、不重复记流水。"""
    order_no, delivery_no = env.deliverable()
    env.grab(delivery_no)
    again = env.grab(delivery_no)

    assert again == {"delivery_no": delivery_no, "result": "idempotent"}
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.ASSIGNED)
    assigned_events = [row for row in env.ledger_of(order_no)
                       if str(row["event"]) == "delivery_assigned"]
    assert len(assigned_events) == 1
    assert len(env.logs(target_no=order_no, log_type="assign")) == 1


def test_pick_with_wrong_code_is_rejected(env) -> None:
    """取餐码不对时拒绝取餐，配送单保持已接单且不写取餐日志。"""
    order_no, delivery_no = env.assigned()
    code = env.pick_code(delivery_no)
    wrong = "0000" if code != "0000" else "1111"

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.delivery.pick(conn, env.rider, delivery_no, wrong)
    assert "取餐码不正确" in err.value.message
    assert err.value.status == 422
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.ASSIGNED)
    assert env.delivery_row(delivery_no)["picked_at"] is None
    assert env.logs(target_no=order_no, log_type="pick") == []


def test_pick_then_deliver_completes_order(env) -> None:
    """取餐进入配送中，送达后订单完成并记录两个时间点与两条日志。"""
    order_no, delivery_no = env.assigned()
    env.clock.advance(seconds=120)

    with env.session() as conn:
        picked = env.services.delivery.pick(conn, env.rider, delivery_no,
                                            env.pick_code(delivery_no))
    assert picked["result"] == "picked"
    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.PICKED)
    assert delivery["picked_at"] is not None
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)

    env.clock.advance(seconds=600)
    with env.session() as conn:
        delivered = env.services.delivery.deliver(conn, env.rider, delivery_no)
    assert delivered["result"] == "delivered"
    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.COMPLETED)
    assert order["delivered_at"] is not None
    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.DELIVERED)
    assert delivery["delivered_at"] == order["delivered_at"]
    assert len(env.logs(target_no=order_no, log_type="pick")) == 1
    assert len(env.logs(target_no=order_no, log_type="deliver")) == 1
    assert len(env.notifications(env.customer.id, "订单已完成")) == 1


def test_delivery_fail_requires_reason_then_refunds(env) -> None:
    """配送失败必须选原因；成功后订单取消并全额退款、库存释放、原因落库。"""
    order_no, delivery_no = env.picked(spec=("梅菜肉饼饭", "小份"), qty=2)
    spec = env.spec_id("梅菜肉饼饭", "小份")
    assert env.spec_stock(spec) == 38

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.delivery.fail(conn, env.rider, delivery_no, "天气不好")
    assert "配送失败必须选择原因" in err.value.message
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.PICKED)

    with env.session() as conn:
        result = env.services.delivery.fail(conn, env.rider, delivery_no, "联系不上顾客")
    assert result == {"result": "failed", "order_status": str(OrderStatus.CANCELLED)}

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.FAILED)
    assert delivery["fail_reason"] == "联系不上顾客"
    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.REFUNDED)      # 取消后被退款回执推进
    assert order["cancel_reason"] == "配送失败：联系不上顾客"
    assert env.spec_stock(spec) == 40
    refund = env.refund_of(order_no)
    assert refund["status"] == "refunded"
    assert int(refund["amount_cents"]) == int(order["total_cents"])
    assert len(env.logs(target_no=order_no, log_type="deliver_fail")) == 1
    assert len(env.logs(target_no=order_no, log_type="refund")) == 1
    assert len(env.notifications(env.customer.id, "配送失败，已退款")) == 1


def test_switch_to_pickup_voids_delivery_without_refund(env) -> None:
    """改为自取：配送单作废并写明原因，订单不退款且仍可点送达。"""
    order_no, delivery_no = env.assigned()
    with env.session() as conn:
        result = env.services.delivery.switch_to_pickup(conn, env.rider, delivery_no)
    assert result == {"result": "pickup", "delivery_no": delivery_no}

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.VOID)
    assert str(delivery["void_reason"]).startswith("改为自取")
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)
    assert env.refund_of(order_no) is None                  # 不退款
    assert len(env.notifications(env.customer.id, "请到店取餐")) == 1

    with env.session() as conn:
        done = env.services.delivery.deliver(conn, env.rider, delivery_no)
    assert done["order_status"] == str(OrderStatus.COMPLETED)
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.DELIVERED)
    assert env.refund_of(order_no) is None


def test_withdraw_assign_returns_delivery_to_waiting(env) -> None:
    """撤回指派：配送单回到待接单并清空骑手；订单仍停在配送中以避开未定义回边。"""
    order_no, delivery_no = env.assigned()
    with env.session() as conn:
        result = env.services.delivery.withdraw(conn, env.merchant, delivery_no)
    assert result == {"result": "withdrawn", "delivery_no": delivery_no}

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.WAITING)
    assert delivery["rider_id"] is None
    assert delivery["assigned_at"] is None
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)
    logs = env.logs(target_no=order_no, log_type="assign")
    assert json.loads(logs[-1]["after_json"])["action"] == "withdraw"


def test_withdrawn_delivery_returns_to_pool_and_can_be_grabbed(env) -> None:
    """需求：撤回指派应让配送单回到抢单池并允许再次抢单（REQ-009 异常情况 4）。"""
    _, delivery_no = env.assigned()
    with env.session() as conn:
        env.services.delivery.withdraw(conn, env.merchant, delivery_no)

    with env.session(write=False) as conn:
        pool = [str(row["delivery_no"]) for row in env.services.delivery.pool(conn, env.rider)]
    assert delivery_no in pool
    assert env.grab(delivery_no)["result"] == "assigned"


def test_scan_overdue_reminds_after_ten_minutes(env) -> None:
    """已接单 10 分钟仍未取餐：标记并提醒骑手与商家一次，重复扫描不重复提醒。"""
    _order_no, delivery_no = env.assigned()
    env.clock.advance(seconds=599)
    with env.session() as conn:
        assert env.services.delivery.scan_overdue(conn) == 0

    env.clock.advance(seconds=2)
    with env.session() as conn:
        assert env.services.delivery.scan_overdue(conn) == 1
    delivery = env.delivery_row(delivery_no)
    assert delivery["overdue_notified_at"] is not None
    assert delivery["status"] == str(DeliveryStatus.ASSIGNED)   # 只提醒不改状态
    assert len(env.notifications(env.rider.id, "取餐超时提醒")) == 1
    assert len(env.notifications(env.merchant.id, "骑手取餐超时")) == 1

    with env.session() as conn:
        assert env.services.delivery.scan_overdue(conn) == 0


def test_tasks_only_list_own_deliveries(env) -> None:
    """骑手任务列表只包含自己的配送单，别人的任务不可见。"""
    _order_no, delivery_no = env.assigned()
    with env.session(write=False) as conn:
        mine = [str(row["delivery_no"]) for row in env.services.delivery.tasks(conn, env.rider)]
        others = [str(row["delivery_no"]) for row in env.services.delivery.tasks(conn, env.rider2)]
    assert mine == [delivery_no]
    assert others == []


def test_delivery_not_found_for_unknown_number(env) -> None:
    """不存在的配送单一律 404，不泄露是否存在。"""
    with pytest.raises(NotFound) as err:
        with env.session() as conn:
            env.services.delivery.grab(conn, env.rider, "DL_NOT_EXIST")
    assert err.value.status == 404
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.delivery.pool(conn, env.merchant)
