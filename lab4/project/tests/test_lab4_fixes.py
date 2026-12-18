"""实验四新增回归测试：覆盖植入缺陷与评审/模糊测试发现的真实缺陷。

每个用例都对应一次修复，失败即表示修复被回退。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from domain.errors import Conflict, NotFound, PaymentError, ValidationError
from domain.money import parse_price, to_cents
from infrastructure import repositories as repo
from presentation.server import App, Request, _to_cents


def _request(path: str, query: dict[str, str] | None = None,
             form: dict[str, str] | None = None) -> Request:
    """构造一个不需要登录的请求对象，供 dispatch 级测试使用。"""
    return Request(method="GET", path=path, query=query or {}, form=form or {},
                   cookies={}, ip="127.0.0.1")


def test_static_serves_asset_but_rejects_path_traversal(env) -> None:
    """静态资源只允许 static/ 下的普通文件名，编码后的 ..\\ 不能逃逸。"""
    app = App(env.services)
    ok = app.dispatch(_request("/static/app.css"))
    assert ok.status == 200
    assert b"body" in ok.body

    for bad in ("/static/..\\server.py", "/static/../config.py",
                "/static/..%5cserver.py"):
        assert app.dispatch(_request(bad)).status == 404


@pytest.mark.parametrize("text", ["INF", "Infinity", "-INF", "NaN", "sNaN", "1e999999"])
def test_money_rejects_non_finite_values(text: str) -> None:
    """非有限 Decimal 与超出量化范围的数只能抛 ValidationError，不能泄漏 500。"""
    with pytest.raises(ValidationError):
        to_cents(text)
    with pytest.raises(ValidationError):
        parse_price(text)


def test_http_amount_filter_rejects_non_finite_values() -> None:
    """查询串里的 INF / NaN 不能触发 OverflowError。"""
    assert _to_cents("INF") is None
    assert _to_cents("nan") is None
    assert _to_cents("abc") is None
    assert _to_cents("18.00") == 1800


def test_invalid_query_integer_returns_422(env) -> None:
    """查询串整数解析失败返回 422，而不是进入兜底的 500。"""
    app = App(env.services)
    response = app.dispatch(_request("/api/menu", {"shop_id": "abc"}))
    assert response.status == 422
    assert b"invalid_input" in response.body


def test_catalog_missing_dish_raises_not_found(env) -> None:
    """菜品不存在时必须是 404；修复前会因 dish 为 None 触发 TypeError。"""
    with env.session() as conn:
        with pytest.raises(NotFound):
            env.services.catalog.delete_dish(conn, env.merchant, 999_999)
        with pytest.raises(NotFound):
            env.services.catalog.set_listed(conn, env.merchant, 999_999, True)


def test_update_dish_rejects_category_of_another_shop(env) -> None:
    """菜品不能挂到别家店铺的分类下，防止跨店数据串线。"""
    other = env.second_shop()
    dish_id = env.dish_id("梅菜肉饼饭")
    with env.session() as conn:
        with pytest.raises(ValidationError) as err:
            env.services.catalog.update_dish(
                conn, env.merchant, dish_id, name="梅菜肉饼饭",
                intro="", category_id=other["category_id"],
            )
        row = repo.dish_by_id(conn, dish_id)
    assert "分类" in err.value.message
    assert row is not None and int(row["category_id"]) == env.category_id("主食")


def test_delete_dish_removes_cart_rows_that_reference_its_specs(env) -> None:
    """没有历史订单的菜可以删除；购物车外键引用要先清理，不能抛外键错误。"""
    with env.session() as conn:
        dish_id = env.services.catalog.create_dish(
            conn, env.merchant, env.shop_id, name="购物车里的临时菜",
            category_id=env.category_id("小吃"),
            specs=[{"name": "标准份", "price": "8.80", "stock": 5}],
        )
        spec_id = int(repo.specs_of_dish(conn, dish_id)[0]["id"])
        env.services.catalog.set_listed(conn, env.merchant, dish_id, True)
    env.add_to_cart(spec_id, 2)
    assert env.count("cart_items") == 1

    with env.session() as conn:
        assert env.services.catalog.delete_dish(conn, env.merchant, dish_id) == "已删除"
    assert env.count("cart_items") == 0
    assert env.count("specs", "dish_id = ?", (dish_id,)) == 0


def test_request_cancel_is_not_a_dead_end_while_delivering(env) -> None:
    """配送中不再接受取消申请；状态机中没有商家同意的转换。"""
    order_no, _delivery_no = env.picked()
    with env.session() as conn:
        with pytest.raises(Conflict):
            env.services.order.request_cancel(conn, env.customer, order_no, "不要了")
    assert env.notifications(env.merchant.id, "顾客申请取消") == []

    with env.session(write=False) as conn:
        detail = env.services.order.detail(conn, env.customer, order_no)
    assert all(item["action"] != "request_cancel" for item in detail["actions"])


def test_payment_callback_rejects_payment_of_another_order(env) -> None:
    """签名合法但支付单与订单不匹配：拒绝，不能把另一笔订单标记为已支付。"""
    first = env.unpaid_order(key="mismatch-a")
    second = env.unpaid_order(key="mismatch-b")
    with env.session(write=False) as conn:
        first_order = repo.order_by_no(conn, first)
        second_order = repo.order_by_no(conn, second)
        payment = repo.payment_by_order(conn, int(first_order["id"]))
    assert payment is not None
    total = int(second_order["total_cents"])
    signature = env.gateway.sign(second, str(payment["channel_txn_no"]), total)

    with env.session() as conn:
        with pytest.raises(PaymentError) as err:
            env.services.payment.callback(
                conn, order_no=second, txn_no=str(payment["channel_txn_no"]),
                amount_cents=total, signature=signature,
            )
    assert "不匹配" in err.value.message
    assert env.order_row(first)["status"] == "pending_payment"
    assert env.order_row(second)["status"] == "pending_payment"


def test_business_hours_use_beijing_timezone_independently_of_host(env) -> None:
    """营业时间按北京时间判断，不随运行主机的本地时区漂移。"""
    with env.session() as conn:
        repo.update(conn, "shops", env.shop_id, {"forced_open": 0})

    env.clock.set(datetime(2026, 5, 20, 4, 0, tzinfo=timezone.utc))   # 北京 12:00
    with env.session(write=False) as conn:
        shop = env.services.shop.public_shop(conn, env.shop_id)
    assert env.services.shop.can_order(shop)[0] is True

    env.clock.set(datetime(2026, 5, 20, 14, 0, tzinfo=timezone.utc))  # 北京 22:00
    with env.session(write=False) as conn:
        shop = env.services.shop.public_shop(conn, env.shop_id)
    allowed, reason = env.services.shop.can_order(shop)
    assert allowed is False
    assert "营业时间" in reason
