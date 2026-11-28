"""权限与脱敏测试：隐藏存在性的 404、越权 403、管理员红线与手机号脱敏。

REQ-002 / REQ-012 的口径：
- 看不到的订单一律"订单不存在"（404），不通过 403 泄露存在性；
- 明确属于"越权操作"的动作返回 403，并留下 permission_denied 日志；
- 管理员能看全平台数据，但不能改金额、不能下单。
"""

from __future__ import annotations

import json

import pytest

from application.order_service import OrderService
from domain.enums import OrderStatus, Role
from domain.errors import Forbidden, NotFound, Unauthorized, ValidationError
from domain.models import Account
from domain.policy import mask_phone
from infrastructure import repositories as repo

# 直接验证订单服务的脱敏分支，属于受保护方法，测试内允许访问
# pylint: disable=protected-access


def test_customer_cannot_read_other_customers_order(env) -> None:
    """顾客访问他人订单返回 404（隐藏存在性），列表也只包含自己的订单。"""
    order_no = env.paid_order()

    with pytest.raises(NotFound) as err:
        with env.session(write=False) as conn:
            env.services.order.detail(conn, env.customer2, order_no)
    assert err.value.status == 404
    assert err.value.message == "订单不存在"

    with env.session(write=False) as conn:
        mine = env.services.order.list_orders(conn, env.customer)
        others = env.services.order.list_orders(conn, env.customer2)
        ok = env.services.order.detail(conn, env.customer, order_no)
    assert [str(row["order_no"]) for row in mine["orders"]] == [order_no]
    assert others["total"] == 0
    assert ok["order"]["status"] == str(OrderStatus.PENDING_ACCEPT)


def test_merchant_cannot_read_or_operate_other_shops_order(env) -> None:
    """商家访问他店订单返回 404，接单与拒单同样拒绝。"""
    order_no = env.paid_order()
    with env.session(write=False) as conn:
        other = env.second_shop()
        other_merchant = Account.from_row(repo.account_by_id(conn, other["merchant_id"]))

    for action in ("detail", "accept", "reject"):
        with pytest.raises(NotFound) as err:
            with env.session() as conn:
                if action == "detail":
                    env.services.order.detail(conn, other_merchant, order_no)
                elif action == "accept":
                    env.services.fulfillment.accept(conn, other_merchant, order_no)
                else:
                    env.services.order.reject(conn, other_merchant, order_no, "缺货")
        assert err.value.status == 404
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)
    assert env.count("operation_logs", "log_type = 'reject'") == 0


def test_rider_cannot_operate_another_riders_delivery(env) -> None:
    """骑手操作别人的配送单返回 403，订单详情返回 404（不可见即不存在）。"""
    order_no, delivery_no = env.assigned(rider=env.rider)

    for action in ("pick", "deliver"):
        with pytest.raises(Forbidden) as err:
            with env.session() as conn:
                if action == "pick":
                    env.services.delivery.pick(conn, env.rider2, delivery_no, "0000")
                else:
                    env.services.delivery.deliver(conn, env.rider2, delivery_no)
        assert err.value.status == 403
        assert "不是分配给您的配送单" in err.value.message

    with pytest.raises(NotFound):
        with env.session(write=False) as conn:
            env.services.order.detail(conn, env.rider2, order_no)

    assert env.delivery_row(delivery_no)["status"] == "assigned"
    assert env.order_row(order_no)["status"] == str(OrderStatus.DELIVERING)


def test_rider_cannot_read_order_without_delivery(env) -> None:
    """还没有配送单的订单，骑手看不到（避免骑手遍历待接单订单拿到地址）。"""
    order_no = env.paid_order()
    with pytest.raises(NotFound):
        with env.session(write=False) as conn:
            env.services.order.detail(conn, env.rider, order_no)


def test_admin_cannot_edit_amount_and_denial_is_logged(env) -> None:
    """管理员改金额被拒（403），并留下一条 admin_edit_amount 的越权日志。"""
    order_no = env.paid_order()
    total_before = int(env.order_row(order_no)["total_cents"])

    # 越权日志与业务同事务：调用方在同一事务内捕获 403（表现层语义）
    with env.session() as conn:
        with pytest.raises(Forbidden) as err:
            env.services.admin.refuse_amount_edit(conn, env.admin, order_no)
    assert "不得修改订单金额" in err.value.message
    assert err.value.status == 403

    assert int(env.order_row(order_no)["total_cents"]) == total_before
    logs = env.logs(log_type="permission_denied", actor_id=env.admin.id)
    assert len(logs) == 1
    assert str(logs[0]["target_no"]) == order_no
    payload = json.loads(logs[0]["after_json"])
    assert payload == {"action": "admin_edit_amount", "result": "denied"}


def test_admin_can_read_any_order_but_cannot_submit(env) -> None:
    """管理员可查看全平台订单详情，但不能下单（下单只属于顾客）。"""
    order_no = env.paid_order()
    with env.session(write=False) as conn:
        detail = env.services.order.detail(conn, env.admin, order_no)
    assert detail["order"]["order_no"] == order_no
    assert detail["phone"] == "13900000002"          # 管理员可见完整手机号

    with env.session() as conn:
        env.services.cart.add(conn, env.customer, env.spec_id("梅菜肉饼饭", "小份"), 1)
    address_id = env.address_id()
    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.order.submit(conn, env.admin, idempotency_key="admin-key",
                                      address_id=address_id)
    assert "只有顾客可以下单" in err.value.message
    assert env.count("orders") == 1


def test_merchant_cannot_edit_other_shops_dish(env) -> None:
    """商家改别家菜品被拒（403），价格未变且留下越权日志。"""
    other = env.second_shop()
    with env.session(write=False) as conn:
        other_merchant = Account.from_row(repo.account_by_id(conn, other["merchant_id"]))
    dish = env.dish_id("梅菜肉饼饭")
    spec = env.spec_id("梅菜肉饼饭", "小份")

    with env.session() as conn:
        with pytest.raises(Forbidden) as err:
            env.services.catalog.save_spec(conn, other_merchant, spec, price="99.00")
    assert "其他店铺" in err.value.message

    with env.session(write=False) as conn:
        assert int(repo.spec_by_id(conn, spec)["price_cents"]) == 1800
        assert int(repo.dish_by_id(conn, dish)["listed"]) == 1
    logs = env.logs(log_type="permission_denied", actor_id=other_merchant.id)
    assert len(logs) == 1
    assert str(logs[0]["target_no"]) == str(env.shop_id)


def test_cart_and_pool_are_role_locked(env) -> None:
    """购物车只属于顾客，抢单池与任务只属于骑手。"""
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.cart.view(conn, env.merchant)
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.cart.add(conn, env.admin, env.spec_id(), 1)
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.delivery.pool(conn, env.customer)
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.delivery.tasks(conn, env.merchant)
    with pytest.raises(Forbidden):
        with env.session() as conn:
            env.services.address.list_of(conn, env.merchant)


def test_phone_masking_rules_by_role(env) -> None:
    """手机号脱敏：顾客与管理员明文，商家与骑手在配送中之外一律打码。"""
    order_no, delivery_no = env.assigned(rider=env.rider)
    with env.session(write=False) as conn:
        order = repo.order_with_shop(conn, order_no)
        delivery = repo.delivery_by_no(conn, delivery_no)

    # 直接验策略函数
    assert mask_phone("13900000002") == "139****0002"
    # 直接验订单服务的脱敏分支
    assert OrderService._mask(env.customer, order, delivery, "phone") == "13900000002"
    assert OrderService._mask(env.admin, order, delivery, "phone") == "13900000002"
    assert OrderService._mask(env.merchant, order, delivery, "phone") == "139****0002"
    assert OrderService._mask(env.merchant, order, delivery, "contact") == "周**"
    assert OrderService._mask(env.rider, order, delivery, "phone") == "13900000002"

    # 端到端：配送中骑手可见完整联系方式与地址，送达后立即打码
    with env.session(write=False) as conn:
        riding = env.services.order.detail(conn, env.rider, order_no)
    assert riding["phone"] == "13900000002"
    assert riding["contact"] == "周文朋"
    assert riding["address_visible"] is True
    assert riding["address"].startswith("一号宿舍 3 栋 412 室")

    env.pick(delivery_no)
    env.deliver(delivery_no)
    with env.session(write=False) as conn:
        finished = env.services.order.detail(conn, env.rider, order_no)
    assert finished["phone"] == "139****0002"
    assert finished["contact"] == "周**"
    assert finished["address_visible"] is True       # 送达 1 小时内仍可见

    env.clock.advance(minutes=61)
    with env.session(write=False) as conn:
        expired = env.services.order.detail(conn, env.rider, order_no)
    assert expired["address_visible"] is False
    assert expired["address"] == "地址在配送结束后不可见"
    assert expired["phone"] == "139****0002"


def test_merchant_detail_masks_phone_but_shows_address(env) -> None:
    """商家看得到收货地址（要出餐/打包），但手机号打码、联系人只留姓氏。"""
    order_no = env.paid_order()
    with env.session(write=False) as conn:
        detail = env.services.order.detail(conn, env.merchant, order_no)
    assert detail["phone"] == "139****0002"
    assert detail["contact"] == "周**"
    assert detail["address_visible"] is True
    assert "一号宿舍" in detail["address"]
    assert detail["payment"]["status"] == "paid"
    assert detail["total_yuan"] == "21.00"
    assert [item["action"] for item in detail["actions"]] == ["accept", "reject"]


def test_unauthenticated_and_disabled_account(env) -> None:
    """停用账号的会话立即失效（401），且不能再登录。"""
    extra = env.new_account("13700000008", Role.CUSTOMER, "待停用顾客")
    with env.session() as conn:
        token = env.services.account.login(
            conn, phone="13700000008", password="campus123"
        ).token
        env.services.admin.disable_account(conn, env.admin, extra.id)

    with pytest.raises(Unauthorized) as err:
        with env.session() as conn:
            env.services.account.authenticate(conn, token)
    assert err.value.status == 401

    with pytest.raises(Unauthorized) as err:
        with env.session() as conn:
            env.services.account.login(conn, phone="13700000008", password="campus123")
    assert "停用" in err.value.message


def test_only_admin_can_disable_account(env) -> None:
    """非管理员停用账号被拒，并记录越权日志。"""
    with env.session() as conn:
        with pytest.raises(ValidationError) as err:
            env.services.account.set_status(conn, env.merchant, env.customer.id, "disabled")
    assert "只有平台管理员可以停用账号" in err.value.message
    logs = env.logs(log_type="permission_denied", actor_id=env.merchant.id)
    assert len(logs) == 1
    assert str(logs[0]["target_no"]) == str(env.customer.id)
