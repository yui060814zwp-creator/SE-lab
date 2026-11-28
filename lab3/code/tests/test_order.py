"""订单服务测试：下单原子性、幂等键、取消矩阵、超时关闭。

覆盖 REQ-006/007/011/021 的关键规则，全部通过应用服务的公开方法构造场景，
只在断言阶段用 repositories / SQL 读库。
"""

from __future__ import annotations

import json

import pytest

from domain.enums import DeliveryType, OrderStatus
from domain.errors import Conflict, ValidationError
from infrastructure import repositories as repo


def test_submit_snapshots_price_deducts_stock_and_clears_cart(env) -> None:
    """下单在一个事务内完成：扣库存、固化快照、清空购物车、追加首条流水。"""
    rice = env.spec_id("梅菜肉饼饭", "小份")       # 18.00 元，库存 40
    drink = env.spec_id("酸梅汤", "中杯")          # 5.00 元，库存 100
    env.clear_cart()
    env.add_to_cart(rice, 2)
    env.add_to_cart(drink, 1)

    result = env.submit(key="submit-1", remark="少放辣")

    assert result.order_no
    assert result.intent is not None and result.intent.amount_cents == 4400
    order = env.order_row(result.order_no)
    assert order["status"] == str(OrderStatus.PENDING_PAYMENT)
    assert order["total_cents"] == 2 * 1800 + 500 + env.settings.delivery_fee_cents == 4400
    assert order["delivery_fee_cents"] == 300
    assert order["remark"] == "少放辣"
    assert order["contact_snapshot"] == "周文朋"
    assert "一号宿舍 3 栋 412 室" in order["address_snapshot"]

    # 价格快照：明细记录下单时的单价与名称，后续改价不影响它
    with env.session(write=False) as conn:
        items = repo.order_items(conn, int(order["id"]))
    assert len(items) == 2
    by_spec = {int(item["spec_id"]): item for item in items}
    assert by_spec[rice]["unit_price_cents"] == 1800
    assert by_spec[rice]["qty"] == 2
    assert by_spec[rice]["amount_cents"] == 3600
    assert by_spec[rice]["dish_name"] == "梅菜肉饼饭"
    assert by_spec[rice]["spec_name"] == "小份"
    assert by_spec[drink]["amount_cents"] == 500

    # 库存各扣一次
    assert env.spec_stock(rice) == 38
    assert env.spec_stock(drink) == 99
    # 购物车清空
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 0

    # 状态流水首条：从空状态进入待支付
    ledger = env.ledger_of(result.order_no)
    assert len(ledger) == 1
    assert str(ledger[0]["from_status"]) == ""
    assert str(ledger[0]["to_status"]) == str(OrderStatus.PENDING_PAYMENT)
    assert str(ledger[0]["event"]) == "order_created"
    assert int(ledger[0]["actor_id"]) == env.customer.id

    # 支付单与下单日志同事务写入
    with env.session(write=False) as conn:
        payment = repo.payment_by_order(conn, int(order["id"]))
    assert payment is not None
    assert payment["status"] == "pending"
    assert int(payment["amount_cents"]) == 4400
    assert str(payment["channel"]) == "sandbox"

    logs = env.logs(target_no=result.order_no, log_type="order_submit")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"])["total_cents"] == 4400


def test_idempotent_replay_creates_one_order_and_deducts_once(env) -> None:
    """同一幂等键重复提交只生成一单、只扣一次库存、只写一条下单日志。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 2)

    first = env.submit(key="dup-key")
    second = env.submit(key="dup-key")

    assert second.order_no == first.order_no
    assert second.intent is None
    assert env.count("orders") == 1
    assert env.count("payments") == 1
    assert env.spec_stock(spec) == 38          # 40 - 2，只扣了一次
    assert len(env.logs(target_no=first.order_no, log_type="order_submit")) == 1
    assert len(env.ledger_of(first.order_no)) == 1


def test_idempotent_replay_reports_cart_change(env) -> None:
    """同一幂等键下：购物车内容一致时不提示变化，内容不同时 cart_changed=True。"""
    rice = env.spec_id("梅菜肉饼饭", "小份")
    drink = env.spec_id("酸梅汤", "中杯")
    env.clear_cart()
    env.add_to_cart(rice, 1)
    first = env.submit(key="same-key")

    # 复现一模一样的购物车内容再提交：应识别为同一份内容
    env.add_to_cart(rice, 1)
    same = env.submit(key="same-key")
    assert same.order_no == first.order_no
    assert same.cart_changed is False
    assert env.count("orders") == 1
    assert env.spec_stock(rice) == 39          # 只有首次提交扣过 1 份
    # 重放不会清空购物车，也不会再建单
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 1

    # 加入另一道菜后再次用同一键提交：内容已变化
    env.add_to_cart(drink, 2)
    changed = env.submit(key="same-key")
    assert changed.order_no == first.order_no
    assert changed.cart_changed is True
    assert env.count("orders") == 1
    assert env.spec_stock(drink) == 100        # 新内容没有被扣库存


def test_stock_shortage_rolls_back_the_whole_order(env) -> None:
    """任一行库存不足时整单回滚：先扣过的其他规格库存也要还原。"""
    rice = env.spec_id("梅菜肉饼饭", "小份")
    drink = env.spec_id("酸梅汤", "中杯")
    env.clear_cart()
    env.add_to_cart(rice, 1)
    env.add_to_cart(drink, 2)
    with env.session() as conn:
        env.services.catalog.save_spec(conn, env.merchant, drink, stock=1)  # 只剩 1 份
    stock_rice, stock_drink = env.spec_stock(rice), env.spec_stock(drink)

    with pytest.raises(Conflict) as err:
        with env.session() as conn:
            env.services.order.submit(conn, env.customer, idempotency_key="short-1",
                                      address_id=env.address_id())
    assert "库存不足" in err.value.message
    assert err.value.status == 409

    assert env.spec_stock(rice) == stock_rice          # 已扣的那一行被回滚
    assert env.spec_stock(drink) == stock_drink
    assert env.count("orders") == 0
    assert env.count("order_items") == 0
    assert env.count("payments") == 0
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 2


def test_out_of_range_address_is_rejected_with_pickup_hint(env) -> None:
    """超出配送范围时拒单，并提示"可选择到店自取"，不产生任何订单数据。"""
    with env.session() as conn:
        shop = repo.shop_by_id(conn, env.shop_id)
        far_id = env.services.address.create(
            conn, env.customer, contact="周文朋", phone="13900000002",
            detail="校外公寓 9 栋 901 室",
            lat=float(shop["lat"]) + 0.5, lng=float(shop["lng"]),
        )
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 1)

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.order.submit(conn, env.customer, idempotency_key="far-1",
                                      address_id=int(far_id))
    assert err.value.status == 422
    assert "超出配送范围" in err.value.message
    assert "自取" in err.value.message
    assert err.value.detail == {"pickup_available": True}
    assert env.count("orders") == 0
    assert env.spec_stock(spec) == 40
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 1


def test_resting_shop_rejects_new_orders(env) -> None:
    """店铺状态为休息中时下单被拒；切回营业中后同一购物车可以正常下单。"""
    with env.session() as conn:
        env.services.shop.set_status(conn, env.merchant, env.shop_id, "resting")
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 1)

    with pytest.raises(ValidationError) as err:
        env.submit(key="rest-1")
    assert "休息中" in err.value.message
    assert env.count("orders") == 0

    with env.session() as conn:
        env.services.shop.set_status(conn, env.merchant, env.shop_id, "open")
    assert env.submit(key="rest-2").order_no.startswith("CB")
    assert env.count("orders") == 1


def test_cancel_pending_payment_closes_without_refund(env) -> None:
    """待支付订单取消只关闭并释放库存，不产生退款单，支付单保持待支付。"""
    order_no = env.unpaid_order(spec=("梅菜肉饼饭", "小份"), qty=2)
    spec = env.spec_id("梅菜肉饼饭", "小份")
    assert env.spec_stock(spec) == 38

    with env.session() as conn:
        result = env.services.order.cancel(conn, env.customer, order_no)
    assert result["mode"] == "closed"

    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.CLOSED)
    assert order["cancel_by"] == "customer"
    assert order["cancel_reason"] == "顾客取消未支付订单"
    assert order["cancelled_at"] is not None
    assert env.spec_stock(spec) == 40                 # 库存已释放
    assert env.refund_of(order_no) is None             # 未支付不退款
    with env.session(write=False) as conn:
        payment = repo.payment_by_order(conn, int(order["id"]))
    assert payment["status"] == "pending"
    assert len(env.logs(target_no=order_no, log_type="cancel")) == 1
    events = [str(row["event"]) for row in env.ledger_of(order_no)]
    assert events == ["order_created", "customer_cancel"]


def test_cancel_pending_accept_refunds_within_same_transaction(env) -> None:
    """待接单取消：状态转已退款、全额退款单退款成功、库存释放、日志齐全。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"), qty=2)
    spec = env.spec_id("梅菜肉饼饭", "小份")
    total = int(env.order_row(order_no)["total_cents"])
    assert env.spec_stock(spec) == 38

    with env.session() as conn:
        result = env.services.order.cancel(conn, env.customer, order_no, reason="临时有事")
    assert result["mode"] == "cancelled"
    assert result["refund_status"] == "refunded"

    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.REFUNDED)
    assert order["cancel_reason"] == "临时有事"
    assert order["refund_done_at"] is not None
    refund = env.refund_of(order_no)
    assert refund is not None
    assert refund["status"] == "refunded"
    assert int(refund["amount_cents"]) == total == 2 * 1800 + 300
    assert refund["done_at"] is not None
    assert env.spec_stock(spec) == 40
    assert len(env.logs(target_no=order_no, log_type="cancel")) == 1
    assert len(env.logs(target_no=order_no, log_type="refund")) == 1
    events = [str(row["event"]) for row in env.ledger_of(order_no)]
    assert events == ["order_created", "pay_success",
                      "customer_cancel_pending_accept", "refund_success"]
    assert len(env.notifications(env.customer.id, "退款已完成")) == 1


def test_cancel_preparing_only_submits_application(env) -> None:
    """制作中顾客只能提交取消申请：订单不变、不退款、商家收到通知与日志。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"))
    env.accept(order_no)

    with env.session() as conn:
        result = env.services.order.cancel(conn, env.customer, order_no, reason="太慢了")
    assert result["mode"] == "request"
    assert "商家同意" in result["message"]
    assert env.order_row(order_no)["status"] == str(OrderStatus.PREPARING)
    assert env.refund_of(order_no) is None
    logs = env.logs(target_no=order_no, log_type="cancel")
    assert len(logs) == 1
    assert json.loads(logs[0]["after_json"])["action"] == "request_cancel"
    assert len(env.notifications(env.merchant.id, "顾客申请取消")) == 1


def test_completed_order_cannot_be_cancelled(env) -> None:
    """已完成为终态，任何角色都不能再取消，也不会补出退款单。"""
    order_no, _delivery_no = env.completed()
    assert env.order_row(order_no)["status"] == str(OrderStatus.COMPLETED)

    with pytest.raises(Conflict) as err:
        with env.session() as conn:
            env.services.order.cancel(conn, env.customer, order_no)
    assert err.value.status == 409
    assert env.order_row(order_no)["status"] == str(OrderStatus.COMPLETED)
    assert env.refund_of(order_no) is None


def test_repeat_cancel_does_not_create_second_refund(env) -> None:
    """重复取消被状态机拒绝，退款单唯一索引保证只有一条。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"))
    with env.session() as conn:
        env.services.order.cancel(conn, env.customer, order_no)
    assert env.refund_of(order_no) is not None

    with pytest.raises(Conflict):
        with env.session() as conn:
            env.services.order.cancel(conn, env.customer, order_no)
    assert env.count("refunds", "order_id = (SELECT id FROM orders WHERE order_no = ?)",
                     (order_no,)) == 1
    assert env.order_row(order_no)["status"] == str(OrderStatus.REFUNDED)


def test_unpaid_order_closed_after_fifteen_minutes(env) -> None:
    """15 分钟未支付由定时任务关闭并释放库存；再次扫描不会重复处理。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    order_no = env.unpaid_order(qty=3)
    assert env.spec_stock(spec) == 37

    env.clock.advance(seconds=14 * 60)                 # 还差一分钟
    with env.session() as conn:
        assert env.services.order.close_unpaid_orders(conn) == 0
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_PAYMENT)

    env.clock.advance(seconds=61)                      # 超过 15 分钟
    with env.session() as conn:
        assert env.services.order.close_unpaid_orders(conn) == 1
    order = env.order_row(order_no)
    assert order["status"] == str(OrderStatus.CLOSED)
    assert order["cancel_by"] == "system"
    assert "未支付" in order["cancel_reason"]
    assert env.spec_stock(spec) == 40
    assert env.refund_of(order_no) is None
    events = [str(row["event"]) for row in env.ledger_of(order_no)]
    assert events == ["order_created", "pay_timeout"]
    with env.session() as conn:
        assert env.services.order.close_unpaid_orders(conn) == 0


def test_pickup_order_has_no_delivery_fee_and_shop_address_snapshot(env) -> None:
    """到店自取不收配送费，地址快照写店铺地址，联系人取顾客本人。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 1)
    result = env.submit(key="pickup-1", delivery_type=DeliveryType.PICKUP)

    order = env.order_row(result.order_no)
    assert order["delivery_type"] == "pickup"
    assert order["delivery_fee_cents"] == 0
    assert order["total_cents"] == 1800
    assert str(order["address_snapshot"]).startswith("到店自取：")
    assert order["contact_snapshot"] == "周文朋"
    assert order["phone_snapshot"] == "13900000002"
