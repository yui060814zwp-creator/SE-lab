"""支付回调与商家履约测试：验签、回调幂等、超时支付退款、提醒/自动取消、出餐与自取。

回调处理顺序是不可调换的（实验二图 10）：
先验签 → 再按渠道交易号判重 → 最后写状态；任何一步失败都不改订单状态但留日志。
"""

from __future__ import annotations

import json

import pytest

from domain.enums import DeliveryStatus, DeliveryType, OrderStatus
from domain.models import Account
from domain.errors import IllegalTransition, PaymentError, ValidationError
from infrastructure import repositories as repo


def _payment_of(env, order_no: str):
    """取订单的支付单行。"""
    with env.session(write=False) as conn:
        order = repo.order_by_no(conn, order_no)
        assert order is not None
        return repo.payment_by_order(conn, int(order["id"]))


def test_callback_with_bad_signature_keeps_state_and_logs(env) -> None:
    """验签失败：订单与支付单都不变，但留一条 signature_failed 的支付结果日志。"""
    order_no = env.unpaid_order()
    payment = _payment_of(env, order_no)

    with env.session() as conn:
        with pytest.raises(PaymentError) as err:
            env.services.payment.callback(
                conn, order_no=order_no, txn_no=str(payment["channel_txn_no"]),
                amount_cents=int(payment["amount_cents"]), signature="forged-signature",
            )
    assert err.value.status == 409
    assert "验签失败" in err.value.message

    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_PAYMENT)
    assert _payment_of(env, order_no)["status"] == "pending"
    assert len(env.ledger_of(order_no)) == 1          # 只有建单那一行
    logs = env.logs(target_no=order_no, log_type="pay_result")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"]) == {"result": "signature_failed"}


def test_valid_callback_moves_order_to_pending_accept(env) -> None:
    """正确签名的回调把订单推进到待接单，并记下支付时间与支付结果日志。"""
    order_no = env.unpaid_order(spec=("梅菜肉饼饭", "小份"), qty=2)

    with env.session() as conn:
        info = env.services.payment.intent(conn, env.customer, order_no)
    assert info["amount_cents"] == 3900
    assert info["amount_yuan"] == "39.00"
    assert info["remaining_seconds"] == env.settings.pay_timeout_seconds
    assert info["channel"] == "sandbox"
    assert info["sandbox"] is True

    env.clock.advance(seconds=30)
    result = env.pay(order_no)
    assert result == {"result": "paid", "order_no": order_no,
                      "status": str(OrderStatus.PENDING_ACCEPT)}

    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.PENDING_ACCEPT)
    assert order["paid_at"] is not None
    assert _payment_of(env, order_no)["status"] == "paid"
    events = [str(row["event"]) for row in env.ledger_of(order_no)]
    assert events == ["order_created", "pay_success"]
    logs = env.logs(target_no=order_no, log_type="pay_result")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"]) == {"result": "paid",
                                                 "status": str(OrderStatus.PENDING_ACCEPT)}
    assert len(env.notifications(env.merchant.id, "新订单待接单")) == 1
    assert len(env.notifications(env.customer.id, "支付成功")) == 1


def test_duplicate_callback_is_idempotent(env) -> None:
    """重复回调只返回 idempotent：支付单一条、状态只变一次、流水只有一条 pay_success。"""
    order_no = env.unpaid_order()
    env.pay(order_no)
    again = env.pay(order_no)

    assert again["result"] == "idempotent"
    assert env.count("payments", "order_id = (SELECT id FROM orders WHERE order_no = ?)",
                     (order_no,)) == 1
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)
    pay_events = [row for row in env.ledger_of(order_no) if str(row["event"]) == "pay_success"]
    assert len(pay_events) == 1
    assert len(env.logs(target_no=order_no, log_type="pay_result")) == 1


def test_callback_with_mismatched_amount_is_rejected(env) -> None:
    """签名合法但金额与订单不一致：拒绝并记录 expected/got，订单保持待支付。"""
    order_no = env.unpaid_order()
    payment = _payment_of(env, order_no)
    total = int(env.order_row(order_no)["total_cents"])
    wrong = total - 100

    with env.session() as conn:
        signature = env.gateway.sign(order_no, str(payment["channel_txn_no"]), wrong)
        with pytest.raises(PaymentError) as err:
            env.services.payment.callback(
                conn, order_no=order_no, txn_no=str(payment["channel_txn_no"]),
                amount_cents=wrong, signature=signature,
            )
    assert "金额" in err.value.message
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_PAYMENT)
    logs = env.logs(target_no=order_no, log_type="pay_result")
    payload = json.loads(logs[-1]["after_json"])
    assert payload == {"result": "amount_mismatch", "expected": total, "got": wrong}


def test_late_callback_after_timeout_triggers_auto_refund(env) -> None:
    """订单已因超时关闭后才到达的支付回调：不改订单状态，自动全额退款。"""
    order_no = env.unpaid_order()
    env.clock.advance(seconds=16 * 60)
    with env.session() as conn:
        assert env.services.order.close_unpaid_orders(conn) == 1
    assert env.order_row(order_no)["status"] == str(OrderStatus.CLOSED)

    payment = _payment_of(env, order_no)
    with env.session() as conn:
        result = env.services.payment.callback(
            conn, order_no=order_no, txn_no=str(payment["channel_txn_no"]),
            amount_cents=int(payment["amount_cents"]),
            signature=env.gateway.sign(order_no, str(payment["channel_txn_no"]),
                                       int(payment["amount_cents"])),
        )
    assert result["result"] == "late_payment_refunded"
    assert result["refund_status"] == "refunded"
    assert env.order_row(order_no)["status"] == str(OrderStatus.CLOSED)   # 不回退状态
    assert _payment_of(env, order_no)["status"] == "paid"                 # 钱确实收到了
    refund = env.refund_of(order_no)
    assert refund is not None and refund["status"] == "refunded"
    assert "超时支付" in str(refund["reason"])
    assert len(env.notifications(env.customer.id, "超时支付已退款")) == 1


def test_accept_reminder_at_three_minutes(env) -> None:
    """已支付 3 分钟未接单：提醒商家一次，不取消；重复扫描不重复提醒。"""
    order_no = env.paid_order()
    env.clock.advance(seconds=181)

    with env.session() as conn:
        assert env.services.fulfillment.scan_timeouts(conn) == {"reminded": 1, "cancelled": 0}
    assert env.order_row(order_no)["accept_reminded_at"] is not None
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)
    assert len(env.notifications(env.merchant.id, "订单即将超时")) == 1
    assert env.refund_of(order_no) is None

    with env.session() as conn:
        assert env.services.fulfillment.scan_timeouts(conn) == {"reminded": 0, "cancelled": 0}


def test_auto_cancel_at_five_minutes(env) -> None:
    """已支付 5 分钟未接单：系统取消、全额退款、释放库存并留取消日志。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"), qty=2)
    spec = env.spec_id("梅菜肉饼饭", "小份")
    assert env.spec_stock(spec) == 38
    env.clock.advance(seconds=301)

    with env.session() as conn:
        assert env.services.fulfillment.scan_timeouts(conn) == {"reminded": 0, "cancelled": 1}

    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.REFUNDED)
    assert order["cancel_by"] == "system"
    assert "未接单" in order["cancel_reason"]
    assert env.spec_stock(spec) == 40
    refund = env.refund_of(order_no)
    assert refund is not None and refund["status"] == "refunded"
    assert int(refund["amount_cents"]) == int(order["total_cents"]) == 3900
    logs = env.logs(target_no=order_no, log_type="cancel")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"])["reason"] == "超时未接单"
    assert len(env.notifications(env.customer.id, "订单已自动取消")) == 1
    with env.session() as conn:
        assert env.services.fulfillment.scan_timeouts(conn) == {"reminded": 0, "cancelled": 0}


def test_refund_failure_keeps_order_cancelled_and_enters_manual_queue(env) -> None:
    """退款回执失败：订单停在已取消，退款单进人工队列，不伪装成已退款。"""
    svc = env.failing_refund_service()
    order_no = env.paid_order()
    env.clock.advance(seconds=301)
    with env.session() as conn:
        assert svc.fulfillment.scan_timeouts(conn) == {"reminded": 0, "cancelled": 1}

    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.CANCELLED)   # 不是 refunded
    refund = env.refund_of(order_no)
    assert refund["status"] == "failed"
    assert refund["done_at"] is None
    assert "余额不足" in str(refund["fail_reason"])
    with env.session(write=False) as conn:
        queue = svc.payment.failed_refunds(conn)
    assert [str(row["refund_no"]) for row in queue] == [str(refund["refund_no"])]
    assert len(env.notifications(env.admin.id, "退款失败，需人工处理")) == 1


def test_serve_creates_exactly_one_waiting_delivery(env) -> None:
    """出餐与建配送单同事务：只建一张待接单配送单，重复出餐被状态机拒绝。"""
    order_no = env.paid_order()
    env.accept(order_no)

    delivery_no = env.serve(order_no)
    assert delivery_no.startswith("DL")
    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.WAITING)
    assert delivery["rider_id"] is None
    assert delivery["pick_code"].isdigit() and len(delivery["pick_code"]) == 4
    assert env.count("deliveries") == 1
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_DELIVERY)
    assert env.order_row(order_no)["served_at"] is not None

    logs = env.logs(target_no=order_no, log_type="serve")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"])["delivery_no"] == delivery_no
    assert len(env.notifications(env.customer.id, "商家已出餐")) == 1

    with pytest.raises(IllegalTransition):
        with env.session() as conn:
            env.services.fulfillment.serve(conn, env.merchant, order_no)
    assert env.count("deliveries") == 1


def test_pickup_order_voids_delivery_and_pickup_done_completes(env) -> None:
    """自取订单出餐后配送单直接作废（不进抢单池），商家确认取餐后订单完成。"""
    order_no = env.paid_order(delivery_type=DeliveryType.PICKUP)
    env.accept(order_no)
    delivery_no = env.serve(order_no)

    delivery = env.delivery_row(delivery_no)
    assert delivery["status"] == str(DeliveryStatus.VOID)
    assert "到店自取" in str(delivery["void_reason"])
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_DELIVERY)
    with env.session(write=False) as conn:                       # 不进抢单池
        assert [str(row["delivery_no"]) for row in env.services.delivery.pool(conn, env.rider)] \
            == []

    with env.session() as conn:
        done = env.services.fulfillment.pickup_done(conn, env.merchant, order_no)
    assert done["order"]["status"] == str(OrderStatus.COMPLETED)
    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.COMPLETED)
    assert order["delivered_at"] is not None
    assert env.delivery_row(delivery_no)["status"] == str(DeliveryStatus.DELIVERED)
    assert len(env.logs(target_no=order_no, log_type="deliver")) == 1
    events = [str(row["event"]) for row in env.ledger_of(order_no)]
    assert events == ["order_created", "pay_success", "merchant_accept", "merchant_serve",
                      "delivery_assigned", "rider_delivered"]


def test_pickup_done_rejects_delivery_orders(env) -> None:
    """配送订单不能走"顾客已取餐"，必须由配送人员点送达。"""
    order_no, _ = env.deliverable()
    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.fulfillment.pickup_done(conn, env.merchant, order_no)
    assert "配送订单" in err.value.message
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_DELIVERY)


def test_merchant_reject_requires_reason_then_refunds(env) -> None:
    """拒单必须从 4 类原因中选择；拒单成功后全额退款并释放库存。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"), qty=2)
    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.order.reject(conn, env.merchant, order_no, "心情不好")
    assert "拒单必须选择原因" in err.value.message
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)

    with env.session() as conn:
        result = env.services.order.reject(conn, env.merchant, order_no, "缺货")
    assert result["mode"] == "rejected"
    assert result["refund_status"] == "refunded"
    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.REFUNDED)
    assert order["cancel_reason"] == "商家拒单：缺货"
    assert env.spec_stock(env.spec_id("梅菜肉饼饭", "小份")) == 40
    assert len(env.logs(target_no=order_no, log_type="reject")) == 1
    assert env.refund_of(order_no)["status"] == "refunded"
    assert len(env.notifications(env.customer.id, "订单已被商家拒绝")) == 1


def test_accept_by_other_shop_is_not_found(env) -> None:
    """不是本店的订单，接单返回 404（不泄露"订单存在但无权"）。"""
    order_no = env.paid_order()
    other = env.second_shop()
    with env.session(write=False) as conn:
        other_merchant = repo.account_by_id(conn, other["merchant_id"])

    with pytest.raises(Exception) as err:
        with env.session() as conn:
            env.services.fulfillment.accept(conn, Account.from_row(other_merchant), order_no)
    assert getattr(err.value, "status", None) == 404
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)
