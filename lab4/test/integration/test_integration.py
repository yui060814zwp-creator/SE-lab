"""集成测试：通过真实 HTTP 请求串联表现层、应用层与基础设施层。

一组集成测试覆盖 10 个模块：账号、店铺、菜品、地址、购物车、订单、支付、
履约、配送、统计与审计。测试使用临时 SQLite 与 FixedClock，不依赖外部服务。
"""

from __future__ import annotations

import threading
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

from infrastructure import repositories as repo
from presentation.server import App, Server

CUSTOMER = "13900000002"
MERCHANT = "13900000001"
RIDER = "13900000004"
PASSWORD = "campus123"


def _opener() -> urllib.request.OpenerDirector:
    """带 Cookie 的客户端，按角色各自保存会话。"""
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def _post(opener: urllib.request.OpenerDirector, base: str, path: str,
          data: dict[str, object] | None = None) -> tuple[int, str]:
    """提交表单并跟随 303 跳转，返回（状态码, 页面）。"""
    body = urllib.parse.urlencode(data or {}).encode("utf-8")
    request = urllib.request.Request(base + path, data=body, method="POST")
    with opener.open(request, timeout=15) as response:
        return response.status, response.read().decode("utf-8")


def _get(opener: urllib.request.OpenerDirector, base: str,
         path: str) -> tuple[int, str]:
    """读取页面。"""
    with opener.open(base + path, timeout=15) as response:
        return response.status, response.read().decode("utf-8")


def _login(opener: urllib.request.OpenerDirector, base: str, phone: str) -> None:
    """走真实登录接口拿会话 Cookie。"""
    status, page = _post(opener, base, "/login",
                         {"phone": phone, "password": PASSWORD})
    assert status == 200 and "退出" in page


def test_http_order_lifecycle_across_ten_modules(env) -> None:
    """顾客下单支付 → 商家接单出餐 → 骑手抢单取餐送达 → 统计与审计可见。"""
    server = Server(("127.0.0.1", 0), App(env.services))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        customer = _opener()
        _login(customer, base, CUSTOMER)

        # 菜品查询由店铺/菜品模块提供；这里按已知规格加购，走真实表单
        spec_id = env.spec_id("梅菜肉饼饭", "小份")
        status, page = _post(customer, base, "/cart/add", {"spec_id": spec_id})
        assert status == 200 and "购物车" in page

        status, _page = _post(customer, base, "/orders", {
            "idempotency_key": "http-e2e-1",
            "address_id": env.address_id(),
            "delivery_type": "delivery",
            "remark": "少放辣",
        })
        assert status == 200
        with env.session(write=False) as conn:
            row = repo.one(conn, "SELECT order_no FROM orders ORDER BY id DESC LIMIT 1")
        assert row is not None
        order_no = str(row["order_no"])
        assert env.order_row(order_no)["status"] == "pending_payment"

        status, page = _post(customer, base, f"/pay/{order_no}/sandbox")
        assert status == 200 and "待接单" in page
        assert env.order_row(order_no)["status"] == "pending_accept"

        merchant = _opener()
        _login(merchant, base, MERCHANT)
        _post(merchant, base, f"/merchant/orders/{order_no}/accept")
        _post(merchant, base, f"/merchant/orders/{order_no}/serve")
        delivery = env.delivery_of(order_no)
        assert delivery is not None
        delivery_no = str(delivery["delivery_no"])

        rider = _opener()
        _login(rider, base, RIDER)
        _post(rider, base, f"/rider/grab/{delivery_no}")
        _post(rider, base, f"/rider/task/{delivery_no}/pick",
              {"pick_code": str(delivery["pick_code"])})
        _post(rider, base, f"/rider/task/{delivery_no}/deliver")

        status, page = _get(customer, base, f"/orders/{order_no}")
        assert status == 200 and "已完成" in page
        assert env.order_row(order_no)["status"] == "completed"

        status, page = _get(merchant, base, "/merchant/stats")
        assert status == 200 and "净营业额" in page

        with env.session(write=False) as conn:
            types = {str(item["log_type"])
                     for item in repo.many(conn, "SELECT DISTINCT log_type FROM operation_logs")}
        assert {"login", "order_submit", "pay_result", "accept", "serve",
                "assign", "pick", "deliver"} <= types
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
