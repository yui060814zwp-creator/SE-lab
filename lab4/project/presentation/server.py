"""HTTP 服务：路由、会话、表单处理、错误页与 JSON 接口。

没有引入第三方 Web 框架，原因是本实验要交付"可独立运行、无外部依赖"的实现：
标准库 http.server 足以承载 4 个角色、20 多个页面，也便于在报告里说明每一层职责。
"""

# pylint: disable=unused-argument  # 处理器统一签名 (conn, req)，少数不需要参数

from __future__ import annotations

import json
import math
import re
import secrets
import threading
import traceback
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from application.container import Services
from application.dates import day_bounds, parse_date
from domain.enums import LOG_TYPE_LABELS, Role, ShopStatus
from domain.errors import AppError, Forbidden, NotFound, Unauthorized
from domain.policy import (
    delivery_address_visible,
    mask_phone,
    mask_phone_in_text,
    require_role,
)
from infrastructure import repositories as repo
from infrastructure.clock import seconds_between
from infrastructure.repositories import LogScope
from presentation import pages_admin, pages_customer, pages_merchant, pages_rider
from presentation.ui import card, layout, money, notice

STATIC_DIR = Path(__file__).with_name("static")
COOKIE_NAME = "campus_bite_session"
RIDER_INCOME_PER_ORDER = 400
MAX_REQUEST_BODY = 1_048_576


@dataclass
class Request:
    """一次请求的输入。"""

    method: str
    path: str
    query: dict[str, str]
    form: dict[str, str]
    cookies: dict[str, str]
    ip: str
    account: Any = None
    params: dict[str, str] = field(default_factory=dict)

    def get(self, name: str, default: str = "") -> str:
        """取查询参数。"""
        return self.query.get(name, default)

    def field_value(self, name: str, default: str = "") -> str:
        """取表单字段。"""
        return self.form.get(name, default)


@dataclass
class Response:
    """一次请求的输出。"""

    body: bytes = b""
    status: int = 200
    content_type: str = "text/html; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def html(cls, text: str, status: int = 200) -> Response:
        """HTML 响应。"""
        return cls(text.encode("utf-8"), status)

    @classmethod
    def json(cls, payload: Any, status: int = 200) -> Response:
        """JSON 响应。"""
        return cls(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
                   status, "application/json; charset=utf-8")

    @classmethod
    def redirect(cls, location: str) -> Response:
        """303 跳转，避免刷新重复提交表单。"""
        return cls(b"", HTTPStatus.SEE_OTHER, headers={"Location": location})


def url(path: str, **params: Any) -> str:
    """拼查询串，自动去掉空值。"""
    clean = {key: value for key, value in params.items() if value not in ("", None)}
    if not clean:
        return path
    return f"{path}?{urllib.parse.urlencode(clean)}"


class App:
    """路由分发与业务编排。"""

    def __init__(self, services: Services) -> None:
        self.services = services
        self.routes = self._build_routes()

    # ------------------------------------------------------------------
    # 路由表
    # ------------------------------------------------------------------
    def _build_routes(self) -> list[tuple[str, re.Pattern[str], str]]:
        """表驱动路由：方法 + 正则 + 处理方法名。"""
        table = [
            ("GET", r"^/$", "index"),
            ("GET", r"^/login$", "login_form"),
            ("POST", r"^/login$", "login_submit"),
            ("GET", r"^/register$", "register_form"),
            ("POST", r"^/register$", "register_submit"),
            ("GET", r"^/logout$", "logout"),
            ("GET", r"^/shop$", "shop"),
            ("POST", r"^/cart/add$", "cart_add"),
            ("GET", r"^/cart$", "cart"),
            ("POST", r"^/cart/qty$", "cart_qty"),
            ("POST", r"^/cart/remove$", "cart_remove"),
            ("GET", r"^/checkout$", "checkout"),
            ("POST", r"^/orders$", "order_submit"),
            ("GET", r"^/orders$", "orders"),
            ("GET", r"^/pay/(?P<order_no>[^/]+)$", "pay"),
            ("POST", r"^/pay/(?P<order_no>[^/]+)/sandbox$", "pay_sandbox"),
            ("GET", r"^/orders/(?P<order_no>[^/]+)$", "order_detail"),
            ("POST", r"^/orders/(?P<order_no>[^/]+)/cancel$", "order_cancel"),
            ("POST", r"^/orders/(?P<order_no>[^/]+)/request-cancel$",
             "order_request_cancel"),
            ("GET", r"^/addresses$", "addresses"),
            ("POST", r"^/addresses$", "address_create"),
            ("POST", r"^/addresses/default$", "address_default"),
            ("POST", r"^/addresses/delete$", "address_delete"),
            ("GET", r"^/merchant$", "merchant_workbench"),
            ("POST", r"^/merchant/shop/status$", "merchant_shop_status"),
            ("GET", r"^/merchant/menu$", "merchant_menu"),
            ("POST", r"^/merchant/dish$", "merchant_dish_create"),
            ("POST", r"^/merchant/dish/(?P<dish_id>\d+)/listed$", "merchant_dish_listed"),
            ("POST", r"^/merchant/dish/(?P<dish_id>\d+)/delete$", "merchant_dish_delete"),
            ("POST", r"^/merchant/spec/(?P<spec_id>\d+)$", "merchant_spec_save"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/accept$", "merchant_accept"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/reject$", "merchant_reject"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/serve$", "merchant_serve"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/cancel$", "merchant_cancel"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/agree-cancel$",
             "merchant_agree_cancel"),
            ("POST", r"^/merchant/orders/(?P<order_no>[^/]+)/pickup-done$",
             "merchant_pickup_done"),
            ("POST", r"^/merchant/delivery/(?P<delivery_no>[^/]+)/assign$",
             "merchant_assign"),
            ("POST", r"^/merchant/delivery/(?P<delivery_no>[^/]+)/withdraw$",
             "merchant_withdraw"),
            ("GET", r"^/merchant/stats$", "merchant_stats"),
            ("GET", r"^/merchant/orders/(?P<order_no>[^/]+)$", "order_detail"),
            ("GET", r"^/rider$", "rider_pool"),
            ("GET", r"^/rider/tasks$", "rider_tasks"),
            ("POST", r"^/rider/grab/(?P<delivery_no>[^/]+)$", "rider_grab"),
            ("GET", r"^/rider/task/(?P<delivery_no>[^/]+)$", "rider_task"),
            ("POST", r"^/rider/task/(?P<delivery_no>[^/]+)/pick$", "rider_pick"),
            ("POST", r"^/rider/task/(?P<delivery_no>[^/]+)/deliver$", "rider_deliver"),
            ("POST", r"^/rider/task/(?P<delivery_no>[^/]+)/fail$", "rider_fail"),
            ("POST", r"^/rider/task/(?P<delivery_no>[^/]+)/switch-pickup$",
             "rider_switch_pickup"),
            ("GET", r"^/admin$", "admin_overview"),
            ("GET", r"^/admin/accounts$", "admin_accounts"),
            ("POST", r"^/admin/accounts/(?P<account_id>\d+)/disable$", "admin_disable"),
            ("POST", r"^/admin/accounts/(?P<account_id>\d+)/enable$", "admin_enable"),
            ("GET", r"^/admin/order/(?P<order_no>[^/]+)$", "admin_order"),
            ("POST", r"^/admin/order/(?P<order_no>[^/]+)/void$", "admin_void"),
            ("POST", r"^/admin/order/(?P<order_no>[^/]+)/amount$", "admin_amount"),
            ("GET", r"^/admin/stats$", "admin_stats"),
            ("GET", r"^/logs$", "logs"),
            ("GET", r"^/api/health$", "api_health"),
            ("GET", r"^/api/menu$", "api_menu"),
            ("GET", r"^/api/orders$", "api_orders"),
            ("GET", r"^/api/orders/(?P<order_no>[^/]+)$", "api_order"),
            ("GET", r"^/api/logs$", "api_logs"),
            ("GET", r"^/api/stats$", "api_stats"),
        ]
        return [(method, re.compile(pattern), handler) for method, pattern, handler in table]

    # ------------------------------------------------------------------
    # 分发
    # ------------------------------------------------------------------
    def dispatch(self, req: Request) -> Response:
        """路由匹配 → 打开事务 → 鉴权 → 调用处理方法 → 统一异常处理。"""
        if req.path.startswith("/static/"):
            return self._static(req.path)
        handler: Callable[..., Response] | None = None
        for method, pattern, name in self.routes:
            if method != req.method:
                continue
            match = pattern.match(req.path)
            if match:
                req.params = {key: urllib.parse.unquote(value)
                              for key, value in match.groupdict().items()}
                handler = getattr(self, f"handle_{name}")
                break
        if handler is None:
            return self._error(404, "页面不存在", req)
        try:
            if req.path in ("/login", "/register", "/api/health"):
                with self.services.session() as conn:
                    return handler(conn, req)
            with self.services.session(write=req.method == "POST") as conn:
                req.account = self._resolve_account(conn, req)
                return handler(conn, req)
        except AppError as exc:
            self._record_denied(req, exc)
            return self._error(exc.status, exc.message, req, code=exc.code)
        except (ValueError, OverflowError):
            # 查询串或表单里的整数/浮点解析失败属于输入错误，不应升级为 500
            return self._error(422, "请求参数格式不正确", req, code="invalid_input")
        except Exception:  # pylint: disable=broad-except - 兜底，避免进程退出
            traceback.print_exc()
            return self._error(500, "服务暂时不可用，请稍后再试", req)

    def _record_denied(self, req: Request, exc: AppError) -> None:
        """403 的越权日志用新事务补写。

        服务里写的越权日志会随业务事务一起回滚，表现层在回滚之后补一条，
        才能保证"被拒绝的请求也留痕"（REQ-019 异常情况 1）。
        """
        if req.account is None or exc.status != HTTPStatus.FORBIDDEN:
            return
        try:
            with self.services.session() as conn:
                self.services.audit.record(
                    conn, actor_id=req.account.id, actor_role=req.account.role,
                    log_type="permission_denied", target_type="request",
                    target_no=req.path,
                    after={"result": "denied", "message": exc.message}, ip=req.ip,
                )
        except Exception:  # pylint: disable=broad-except - 留痕失败不影响错误响应
            traceback.print_exc()

    def _resolve_account(self, conn: Any, req: Request) -> Any:
        """按 Cookie 取当前账号；未登录返回 None。"""
        token = req.cookies.get(COOKIE_NAME, "")
        if not token:
            return None
        try:
            return self.services.account.authenticate(conn, token)
        except Unauthorized:
            return None

    def _static(self, path: str) -> Response:
        """静态资源：只允许 static/ 下没有路径分隔符的普通文件名。"""
        name = path[len("/static/"):] if path.startswith("/static/") else ""
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            return Response.html("not found", 404)
        root = STATIC_DIR.resolve()
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return Response.html("not found", 404)
        if not target.is_file():
            return Response.html("not found", 404)
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
        }.get(target.suffix, "application/octet-stream")
        return Response(target.read_bytes(), 200, content_type)

    def _error(self, status: int, message: str, req: Request, *,
               code: str = "") -> Response:
        """错误响应：接口返回 JSON，页面返回带提示的 HTML。"""
        if req.path.startswith("/api/"):
            return Response.json({"ok": False, "code": code or "error",
                                  "message": message}, status)
        body = card("操作未完成", notice(message, "danger")
                    + '<div class="center mt8"><a class="btn ghost" href="/">返回首页</a></div>')
        return Response.html(layout("提示", body, account=req.account), status)

    def _require_login(self, req: Request) -> Any:
        """未登录时跳转登录页（由异常转换为跳转）。"""
        if req.account is None:
            raise Unauthorized("请先登录")
        return req.account

    def _redirect_msg(self, path: str, message: str = "", tone: str = "") -> Response:
        """带提示的跳转。"""
        return Response.redirect(url(path, msg=message, tone=tone))

    # ------------------------------------------------------------------
    # 通用页面
    # ------------------------------------------------------------------
    def handle_index(self, conn: Any, req: Request) -> Response:
        """首页按角色跳到各自工作台。"""
        account = req.account
        if account is None:
            return Response.redirect("/login")
        target = {
            Role.CUSTOMER: "/shop",
            Role.MERCHANT: "/merchant",
            Role.RIDER: "/rider",
            Role.ADMIN: "/admin",
        }.get(account.role, "/login")
        return Response.redirect(target)

    def handle_login_form(self, conn: Any, req: Request) -> Response:
        """登录页。"""
        if req.account is not None:
            return Response.redirect("/")
        return Response.html(
            pages_customer.login_page(req.get("msg"), req.get("tone"), mode="login")
        )

    def handle_login_submit(self, conn: Any, req: Request) -> Response:
        """登录提交。"""
        result = self.services.account.login(
            conn, phone=req.field_value("phone"), password=req.field_value("password"),
            ip=req.ip,
        )
        response = Response.redirect("/")
        response.headers["Set-Cookie"] = (
            f"{COOKIE_NAME}={result.token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
        )
        return response

    def handle_register_form(self, conn: Any, req: Request) -> Response:
        """注册页。"""
        return Response.html(
            pages_customer.login_page(req.get("msg"), req.get("tone"), mode="register")
        )

    def handle_register_submit(self, conn: Any, req: Request) -> Response:
        """注册提交后直接登录。"""
        account = self.services.account.register(
            conn,
            phone=req.field_value("phone"),
            password=req.field_value("password"),
            role=req.field_value("role", "customer"),
            name=req.field_value("name"),
        )
        result = self.services.account.login(
            conn, phone=account.phone, password=req.field_value("password"), ip=req.ip
        )
        response = Response.redirect("/")
        response.headers["Set-Cookie"] = (
            f"{COOKIE_NAME}={result.token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
        )
        return response

    def handle_logout(self, conn: Any, req: Request) -> Response:
        """退出登录。"""
        token = req.cookies.get(COOKIE_NAME, "")
        if token:
            self.services.account.logout(conn, token)
        response = Response.redirect("/login")
        response.headers["Set-Cookie"] = f"{COOKIE_NAME}=; Path=/; Max-Age=0"
        return response

    # ------------------------------------------------------------------
    # 顾客端
    # ------------------------------------------------------------------
    def handle_shop(self, conn: Any, req: Request) -> Response:
        """店铺点餐页。"""
        account = self._require_login(req)
        require_role(account.role, Role.CUSTOMER)
        shops = repo.shops_all(conn)
        if not shops:
            raise NotFound("还没有营业中的店铺")
        shop = shops[0]
        filters = {
            "keyword": req.get("keyword"),
            "category": req.get("category"),
            "price_min": req.get("price_min"),
            "price_max": req.get("price_max"),
            "in_stock": req.get("in_stock") == "1",
        }
        price_min = _to_cents(filters["price_min"])
        price_max = _to_cents(filters["price_max"])
        menu = self.services.catalog.menu(
            conn, int(shop["id"]), keyword=filters["keyword"],
            category_id=int(filters["category"]) if filters["category"] else None,
            price_min=price_min, price_max=price_max, in_stock=filters["in_stock"],
        )
        cart = self.services.cart.view(conn, account)
        can_order = self.services.shop.can_order(
            self.services.shop.public_shop(conn, int(shop["id"]))
        )
        return Response.html(pages_customer.shop_page(
            account, shop, menu, filters=filters, can_order=can_order,
            cart_count=cart["count"], flash=req.get("msg"), tone=req.get("tone"),
        ))

    def handle_cart_add(self, conn: Any, req: Request) -> Response:
        """加购。"""
        account = self._require_login(req)
        self.services.cart.add(conn, account, int(req.field_value("spec_id") or 0))
        return self._redirect_msg("/cart", "已加入购物车")

    def handle_cart(self, conn: Any, req: Request) -> Response:
        """购物车页。"""
        account = self._require_login(req)
        cart = self.services.cart.view(conn, account)
        return Response.html(pages_customer.cart_page(
            account, cart, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_cart_qty(self, conn: Any, req: Request) -> Response:
        """改数量。"""
        account = self._require_login(req)
        result = self.services.cart.update_qty(
            conn, account, int(req.field_value("item_id") or 0),
            req.field_value("qty", "0"),
        )
        message = "已移除" if result == "removed" else "数量已更新"
        return self._redirect_msg("/cart", message)

    def handle_cart_remove(self, conn: Any, req: Request) -> Response:
        """删除购物车行。"""
        account = self._require_login(req)
        self.services.cart.remove(conn, account, int(req.field_value("item_id") or 0))
        return self._redirect_msg("/cart", "已删除")

    def handle_checkout(self, conn: Any, req: Request) -> Response:
        """确认订单页：地址、范围校验与幂等键。"""
        account = self._require_login(req)
        cart = self.services.cart.view(conn, account)
        shop = self.services.shop.public_shop(conn, int(cart["shop"]["id"])) \
            if cart["shop"] else None
        if shop is None:
            return self._redirect_msg("/cart", "购物车为空")
        addresses = self.services.address.list_of(conn, account, shop)
        selected = req.get("address_id")
        selected_id = (int(selected) if selected
                       else (int(addresses[0]["id"]) if addresses else None))
        delivery_type = req.get("delivery_type", "delivery")
        check = None
        for address in addresses:
            if selected_id and int(address["id"]) == selected_id:
                check = {
                    "distance_km": address["distance_km"],
                    "out_of_range": address["out_of_range"],
                    "detail_incomplete": address["detail_incomplete"],
                    "radius_km": shop.radius_km,
                    "message": (
                        f"距店铺 {address['distance_km']:.1f} km，超出配送范围"
                        f"（{shop.radius_km:.1f} km），可选择到店自取"
                        if address["out_of_range"] else
                        f"距店铺 {address['distance_km']:.1f} km，在配送范围"
                        f"（{shop.radius_km:.1f} km）内"
                    ),
                }
        key = req.get("idempotency_key") or _new_key()
        return Response.html(pages_customer.checkout_page(
            account, cart, addresses, selected_id=selected_id,
            delivery_type=delivery_type, check=check, idempotency_key=key,
        ))

    def handle_order_submit(self, conn: Any, req: Request) -> Response:
        """提交订单。"""
        account = self._require_login(req)
        result = self.services.order.submit(
            conn, account,
            idempotency_key=req.field_value("idempotency_key"),
            address_id=int(req.field_value("address_id") or 0) or None,
            delivery_type=req.field_value("delivery_type", "delivery"),
            remark=req.field_value("remark"),
            ip=req.ip,
        )
        message = ("内容已变化，请重新下单" if result.cart_changed else
                   "重复提交，已返回首次创建的订单" if result.first else "订单已创建，请完成支付")
        tone = "warn" if result.cart_changed else ""
        return self._redirect_msg(f"/pay/{result.order_no}", message, tone)

    def handle_pay(self, conn: Any, req: Request) -> Response:
        """支付页。"""
        account = self._require_login(req)
        info = self.services.payment.intent(conn, account, req.params["order_no"])
        return Response.html(pages_customer.pay_page(
            account, info, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_pay_sandbox(self, conn: Any, req: Request) -> Response:
        """沙箱支付：走真实回调链路。"""
        account = self._require_login(req)
        result = self.services.payment.sandbox_pay(
            conn, account, req.params["order_no"], ip=req.ip
        )
        message = {
            "paid": "支付成功，已通知商家接单",
            "idempotent": "该笔支付已处理，未重复变更状态",
            "late_payment_refunded": "订单已关闭，已自动发起退款",
        }.get(str(result["result"]), "支付回调已处理")
        tone = "warn" if result["result"] == "late_payment_refunded" else ""
        return self._redirect_msg(f"/orders/{req.params['order_no']}", message, tone)

    def handle_orders(self, conn: Any, req: Request) -> Response:
        """订单列表。"""
        account = self._require_login(req)
        if account.role in (Role.MERCHANT, Role.ADMIN):
            return Response.redirect("/merchant" if account.role == Role.MERCHANT else "/admin")
        status = req.get("status")
        data = self.services.order.list_orders(
            conn, account, statuses=(status,) if status else (), page=int(req.get("page", "1")),
        )
        return Response.html(pages_customer.orders_page(
            account, data, status=status, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_order_detail(self, conn: Any, req: Request) -> Response:
        """订单详情（四类角色共用，按角色脱敏）。"""
        account = self._require_login(req)
        detail = self.services.order.detail(conn, account, req.params["order_no"])
        if account.role == Role.ADMIN:
            return Response.html(pages_admin.order_admin_page(
                account, detail, flash=req.get("msg"), tone=req.get("tone")
            ))
        return Response.html(pages_customer.order_detail_page(
            account, detail, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_order_cancel(self, conn: Any, req: Request) -> Response:
        """取消订单（顾客或商家）。"""
        account = self._require_login(req)
        result = self.services.order.cancel(
            conn, account, req.params["order_no"],
            reason=req.field_value("reason"), ip=req.ip,
        )
        message = {
            "closed": "订单已关闭，库存已释放",
            "cancelled": f'订单已取消，退款状态：{result.get("refund_status", "")}',
            "request": result.get("message", "已提交取消申请"),
        }.get(str(result.get("mode")), "已处理")
        return self._redirect_msg(f"/orders/{req.params['order_no']}", message)

    def handle_order_request_cancel(self, conn: Any, req: Request) -> Response:
        """顾客申请取消。"""
        account = self._require_login(req)
        result = self.services.order.request_cancel(
            conn, account, req.params["order_no"], req.field_value("reason")
        )
        return self._redirect_msg(f"/orders/{req.params['order_no']}",
                                  result.get("message", "已提交申请"))

    def handle_addresses(self, conn: Any, req: Request) -> Response:
        """地址列表。"""
        account = self._require_login(req)
        shops = repo.shops_all(conn)
        shop = self.services.shop.public_shop(conn, int(shops[0]["id"]))
        addresses = self.services.address.list_of(conn, account, shop)
        return Response.html(pages_customer.addresses_page(
            account, addresses, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_address_create(self, conn: Any, req: Request) -> Response:
        """新增地址，按页面上的"大致位置"换算经纬度。"""
        account = self._require_login(req)
        landmark = int(req.field_value("landmark", "0") or 0)
        label, dlat, dlng = pages_customer.LANDMARKS[
            max(0, min(landmark, len(pages_customer.LANDMARKS) - 1))
        ]
        shops = repo.shops_all(conn)
        shop = shops[0]
        lat = float(shop["lat"]) + dlat
        lng = float(shop["lng"]) + dlng
        self.services.address.create(
            conn, account, contact=req.field_value("contact"),
            phone=req.field_value("phone"), detail=req.field_value("detail"),
            is_default=req.field_value("is_default") == "1", lat=lat, lng=lng,
        )
        return self._redirect_msg("/addresses", f"已保存地址（{label}）")

    def handle_address_default(self, conn: Any, req: Request) -> Response:
        """设为默认地址。"""
        account = self._require_login(req)
        self.services.address.set_default(
            conn, account, int(req.field_value("address_id") or 0)
        )
        return self._redirect_msg("/addresses", "已设为默认地址")

    def handle_address_delete(self, conn: Any, req: Request) -> Response:
        """删除地址。"""
        account = self._require_login(req)
        self.services.address.delete(conn, account, int(req.field_value("address_id") or 0))
        return self._redirect_msg("/addresses", "地址已删除")

    # ------------------------------------------------------------------
    # 商家端
    # ------------------------------------------------------------------
    def handle_merchant_workbench(self, conn: Any, req: Request) -> Response:
        """接单工作台。"""
        account = self._require_login(req)
        require_role(account.role, Role.MERCHANT)
        shop = self.services.shop.resolve(
            conn, account, int(req.get("shop_id")) if req.get("shop_id") else None
        )
        workbench = self._workbench(conn, shop)
        return Response.html(pages_merchant.workbench_page(
            account, shop=repo.shop_by_id(conn, shop.id), shops=self.services.shop.shops_of(
                conn, account),
            workbench=workbench, flash=req.get("msg"), tone=req.get("tone"),
        ))

    def _workbench(self, conn: Any, shop: Any) -> dict[str, Any]:
        """工作台数据：今日指标、三段订单、骑手列表与倒计时。"""
        now = self.services.ctx.clock.now()
        pending = []
        for row in repo.many(
            conn,
            "SELECT o.*, (SELECT COALESCE(SUM(i.qty), 0) FROM order_items i"
            " WHERE i.order_id = o.id) AS item_count FROM orders o"
            " WHERE o.shop_id = ? AND o.status = 'pending_accept'"
            " ORDER BY o.paid_at",
            (shop.id,),
        ):
            left = self.services.settings.accept_timeout_seconds - seconds_between(
                row["paid_at"], now
            )
            pending.append({"order": row, "seconds_left": max(0, int(left))})
        preparing = repo.many(
            conn,
            "SELECT * FROM orders WHERE shop_id = ? AND status = 'preparing'"
            " ORDER BY accepted_at",
            (shop.id,),
        )
        pending_delivery = [
            {"order": order, "delivery": repo.delivery_by_order(conn, int(order["id"]))}
            for order in repo.many(
                conn,
                "SELECT * FROM orders WHERE shop_id = ? AND status = 'pending_delivery'"
                " ORDER BY served_at",
                (shop.id,),
            )
        ]
        return {
            "snapshot": self.services.stats.today_snapshot(conn, shop.id),
            "pending": pending,
            "preparing": preparing,
            "pending_delivery": pending_delivery,
            "riders": repo.accounts_of_role(conn, Role.RIDER),
        }

    def handle_merchant_shop_status(self, conn: Any, req: Request) -> Response:
        """切换营业状态。"""
        account = self._require_login(req)
        shop_id = int(req.field_value("shop_id") or 0)
        self.services.shop.set_status(
            conn, account, shop_id, req.field_value("status", ShopStatus.OPEN)
        )
        return self._redirect_msg("/merchant", "营业状态已更新，顾客端立即生效")

    def handle_merchant_menu(self, conn: Any, req: Request) -> Response:
        """菜品与规格管理。"""
        account = self._require_login(req)
        require_role(account.role, Role.MERCHANT)
        shop = self.services.shop.resolve(conn, account)
        dishes = []
        for row in repo.dishes_of_shop(conn, shop.id, listed_only=False, limit=200):
            item = dict(row)
            item["specs"] = [dict(spec) for spec in repo.specs_of_dish(conn, int(row["id"]))]
            dishes.append(item)
        return Response.html(pages_merchant.menu_page(
            account, dishes=dishes,
            categories=repo.categories_of_shop(conn, shop.id),
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    def handle_merchant_dish_create(self, conn: Any, req: Request) -> Response:
        """新增菜品。"""
        account = self._require_login(req)
        shop = self.services.shop.resolve(conn, account)
        self.services.catalog.create_dish(
            conn, account, shop.id,
            name=req.field_value("name"),
            category_id=int(req.field_value("category_id") or 0),
            intro=req.field_value("intro"),
            specs=[{"name": req.field_value("spec_name", "标准份"),
                    "price": req.field_value("price", "18.00"),
                    "stock": req.field_value("stock", "50")}],
        )
        return self._redirect_msg("/merchant/menu", "菜品已创建（未上架）")

    def handle_merchant_dish_listed(self, conn: Any, req: Request) -> Response:
        """上下架。"""
        account = self._require_login(req)
        message = self.services.catalog.set_listed(
            conn, account, int(req.params["dish_id"]),
            req.field_value("listed", "1") == "1", ip=req.ip,
        )
        return self._redirect_msg("/merchant/menu", message)

    def handle_merchant_dish_delete(self, conn: Any, req: Request) -> Response:
        """删除菜品。"""
        account = self._require_login(req)
        message = self.services.catalog.delete_dish(
            conn, account, int(req.params["dish_id"]), ip=req.ip
        )
        return self._redirect_msg("/merchant/menu", message)

    def handle_merchant_spec_save(self, conn: Any, req: Request) -> Response:
        """保存规格价格、库存与售罄。"""
        account = self._require_login(req)
        self.services.catalog.save_spec(
            conn, account, int(req.params["spec_id"]),
            price=req.field_value("price") or None,
            stock=int(req.field_value("stock")) if req.field_value("stock") else None,
            sold_out=req.field_value("sold_out") == "1", ip=req.ip,
        )
        return self._redirect_msg("/merchant/menu", "规格已保存")

    def handle_merchant_accept(self, conn: Any, req: Request) -> Response:
        """接单。"""
        account = self._require_login(req)
        self.services.fulfillment.accept(conn, account, req.params["order_no"], ip=req.ip)
        return self._redirect_msg("/merchant", "已接单，请尽快出餐")

    def handle_merchant_reject(self, conn: Any, req: Request) -> Response:
        """拒单。"""
        account = self._require_login(req)
        result = self.services.fulfillment.reject(
            conn, account, req.params["order_no"], req.field_value("reason"), ip=req.ip
        )
        return self._redirect_msg(f'/orders/{req.params["order_no"]}',
                                  f'已拒单并退款（{result.get("refund_status")}）')

    def handle_merchant_serve(self, conn: Any, req: Request) -> Response:
        """出餐。"""
        account = self._require_login(req)
        result = self.services.fulfillment.serve(
            conn, account, req.params["order_no"], ip=req.ip
        )
        return self._redirect_msg(
            "/merchant", f'已出餐，配送单 {result["delivery_no"]} 已生成'
        )

    def handle_merchant_cancel(self, conn: Any, req: Request) -> Response:
        """商家取消订单。"""
        account = self._require_login(req)
        result = self.services.order.cancel(
            conn, account, req.params["order_no"], reason="商家原因取消", ip=req.ip
        )
        return self._redirect_msg("/merchant",
                                  f'订单已取消（退款 {result.get("refund_status", "无")}）')

    def handle_merchant_agree_cancel(self, conn: Any, req: Request) -> Response:
        """同意顾客的取消申请。"""
        account = self._require_login(req)
        result = self.services.order.agree_cancel(
            conn, account, req.params["order_no"], ip=req.ip
        )
        return self._redirect_msg("/merchant",
                                  f'已同意取消（退款 {result.get("refund_status", "无")}）')

    def handle_merchant_pickup_done(self, conn: Any, req: Request) -> Response:
        """自取订单确认取餐。"""
        account = self._require_login(req)
        self.services.fulfillment.pickup_done(
            conn, account, req.params["order_no"], ip=req.ip
        )
        return self._redirect_msg("/merchant", "订单已完成")

    def handle_merchant_assign(self, conn: Any, req: Request) -> Response:
        """指派配送人员。"""
        account = self._require_login(req)
        self.services.delivery.assign(
            conn, account, req.params["delivery_no"],
            int(req.field_value("rider_id") or 0), ip=req.ip,
        )
        return self._redirect_msg("/merchant", "已指派配送人员")

    def handle_merchant_withdraw(self, conn: Any, req: Request) -> Response:
        """撤回指派。"""
        account = self._require_login(req)
        self.services.delivery.withdraw(
            conn, account, req.params["delivery_no"], ip=req.ip
        )
        return self._redirect_msg("/merchant", "已撤回指派，配送单回到抢单池")

    def handle_merchant_stats(self, conn: Any, req: Request) -> Response:
        """经营统计。"""
        account = self._require_login(req)
        require_role(account.role, Role.MERCHANT)
        kind = req.get("period", "week")
        stats = self.services.stats.shop_stats(
            conn, account, kind=kind, start_text=req.get("start"),
            end_text=req.get("end"),
        )
        return Response.html(pages_merchant.stats_page(
            account, stats=stats, period_kind=kind,
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    # ------------------------------------------------------------------
    # 配送端
    # ------------------------------------------------------------------
    def _rider_today(self, conn: Any, account: Any) -> dict[str, Any]:
        """配送人员今日完成单量与收入（每单固定 4 元）。"""
        start = self.services.ctx.clock.now().isoformat()[:10]
        rows = repo.many(
            conn,
            "SELECT COUNT(*) AS cnt FROM deliveries WHERE rider_id = ?"
            " AND status = 'delivered' AND delivered_at >= ?",
            (account.id, start),
        )
        done = int(rows[0]["cnt"]) if rows else 0
        active = int(repo.scalar(
            conn,
            "SELECT COUNT(*) FROM deliveries WHERE rider_id = ?"
            " AND status IN ('assigned', 'picked')",
            (account.id,),
        ))
        return {"done": done, "income": f"{done * RIDER_INCOME_PER_ORDER / 100:.2f}",
                "active": active}

    def handle_rider_pool(self, conn: Any, req: Request) -> Response:
        """抢单池与我的任务。"""
        account = self._require_login(req)
        require_role(account.role, Role.RIDER)
        pool = []
        for row in self.services.delivery.pool(conn, account):
            item = dict(row)
            # 未接单前只展示脱敏后的地址文本，完整地址在接单后才可见（REQ-017）
            item["address_snapshot"] = mask_phone_in_text(item["address_snapshot"])
            pool.append(item)
        tasks = self._rider_tasks(conn, account)
        return Response.html(pages_rider.pool_page(
            account, pool=pool, tasks=tasks, today=self._rider_today(conn, account),
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    def handle_rider_tasks(self, conn: Any, req: Request) -> Response:
        """我的配送任务。"""
        account = self._require_login(req)
        require_role(account.role, Role.RIDER)
        return Response.html(pages_rider.tasks_page(
            account, tasks=self._rider_tasks(conn, account),
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    def _rider_tasks(self, conn: Any, account: Any) -> list[dict[str, Any]]:
        """任务列表，附带地址可见性判断。"""
        now = self.services.ctx.clock.now()
        result = []
        for row in self.services.delivery.tasks(conn, account):
            visible = delivery_address_visible(str(row["status"]), row["delivered_at"], now)
            result.append({
                "delivery": row,
                "order": {
                    "order_no": row["order_no"],
                    "status": row["order_status"],
                    "total_cents": row["total_cents"],
                },
                "shop_name": row["shop_name"],
                "shop_address": row["shop_address"],
                "address_snapshot": row["address_snapshot"] if visible
                else "地址在配送结束后不可见",
                "address_visible": visible,
            })
        return result

    def handle_rider_grab(self, conn: Any, req: Request) -> Response:
        """抢单。"""
        account = self._require_login(req)
        result = self.services.delivery.grab(
            conn, account, req.params["delivery_no"], ip=req.ip
        )
        message = "抢单成功，请到店取餐" if result["result"] == "assigned" else "该单已属于你"
        return self._redirect_msg(f'/rider/task/{req.params["delivery_no"]}', message)

    def handle_rider_task(self, conn: Any, req: Request) -> Response:
        """配送执行页。"""
        account = self._require_login(req)
        require_role(account.role, Role.RIDER)
        delivery = repo.delivery_by_no(conn, req.params["delivery_no"])
        if delivery is None or delivery["rider_id"] is None or \
                int(delivery["rider_id"]) != account.id:
            raise NotFound("配送单不存在")
        order = repo.order_by_id(conn, int(delivery["order_id"]))
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        now = self.services.ctx.clock.now()
        visible = delivery_address_visible(str(delivery["status"]), delivery["delivered_at"],
                                          now)
        return Response.html(pages_rider.task_page(
            account,
            item={
                "delivery": delivery, "order": order, "shop_name": shop["name"],
                "shop_address": shop["address"],
                "address": order["address_snapshot"] if visible
                else "地址在配送结束后不可见",
                "address_visible": visible,
                "contact": order["contact_snapshot"][:1] + "**",
                "phone": order["phone_snapshot"] if visible
                else mask_phone(order["phone_snapshot"]),
            },
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    def handle_rider_pick(self, conn: Any, req: Request) -> Response:
        """取餐。"""
        account = self._require_login(req)
        self.services.delivery.pick(
            conn, account, req.params["delivery_no"], req.field_value("pick_code"), ip=req.ip
        )
        return self._redirect_msg(f'/rider/task/{req.params["delivery_no"]}', "已取餐")

    def handle_rider_deliver(self, conn: Any, req: Request) -> Response:
        """送达。"""
        account = self._require_login(req)
        self.services.delivery.deliver(
            conn, account, req.params["delivery_no"], ip=req.ip
        )
        return self._redirect_msg("/rider", "订单已送达，感谢配送")

    def handle_rider_fail(self, conn: Any, req: Request) -> Response:
        """配送失败。"""
        account = self._require_login(req)
        self.services.delivery.fail(
            conn, account, req.params["delivery_no"], req.field_value("reason"), ip=req.ip
        )
        return self._redirect_msg("/rider", "已标记配送失败，订单取消并退款")

    def handle_rider_switch_pickup(self, conn: Any, req: Request) -> Response:
        """改为自取。"""
        account = self._require_login(req)
        self.services.delivery.switch_to_pickup(
            conn, account, req.params["delivery_no"], ip=req.ip
        )
        return self._redirect_msg(f'/rider/task/{req.params["delivery_no"]}',
                                  "已改为到店自取")

    # ------------------------------------------------------------------
    # 管理端
    # ------------------------------------------------------------------
    def handle_admin_overview(self, conn: Any, req: Request) -> Response:
        """平台总览。"""
        account = self._require_login(req)
        data = self.services.admin.overview(conn, account)
        return Response.html(pages_admin.overview_page(
            account, data, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_admin_accounts(self, conn: Any, req: Request) -> Response:
        """账号管理。"""
        account = self._require_login(req)
        keyword = req.get("keyword")
        data = self.services.admin.accounts(conn, account, keyword, int(req.get("page", "1")))
        return Response.html(pages_admin.accounts_page(
            account, data, keyword=keyword, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_admin_disable(self, conn: Any, req: Request) -> Response:
        """停用账号。"""
        account = self._require_login(req)
        self.services.admin.disable_account(
            conn, account, int(req.params["account_id"]), ip=req.ip
        )
        return self._redirect_msg("/admin/accounts", "账号已停用，登录凭证已失效")

    def handle_admin_enable(self, conn: Any, req: Request) -> Response:
        """启用账号。"""
        account = self._require_login(req)
        self.services.admin.enable_account(
            conn, account, int(req.params["account_id"]), ip=req.ip
        )
        return self._redirect_msg("/admin/accounts", "账号已启用")

    def handle_admin_order(self, conn: Any, req: Request) -> Response:
        """管理员查看订单。"""
        account = self._require_login(req)
        detail = self.services.order.detail(conn, account, req.params["order_no"])
        return Response.html(pages_admin.order_admin_page(
            account, detail, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_admin_void(self, conn: Any, req: Request) -> Response:
        """作废订单。"""
        account = self._require_login(req)
        self.services.admin.void_order(
            conn, account, req.params["order_no"], req.field_value("reason"), ip=req.ip
        )
        return self._redirect_msg(f'/admin/order/{req.params["order_no"]}',
                                  "订单已作废并记录原因")

    def handle_admin_amount(self, conn: Any, req: Request) -> Response:
        """管理员改金额：一定被拒绝，用来演示 403 与越权日志。"""
        account = self._require_login(req)
        self.services.admin.refuse_amount_edit(
            conn, account, req.params["order_no"], ip=req.ip
        )
        return Response.redirect("/admin")

    def handle_admin_stats(self, conn: Any, req: Request) -> Response:
        """平台统计。"""
        account = self._require_login(req)
        kind = req.get("period", "last7")
        stats = self.services.stats.platform_stats(
            conn, account, kind=kind, start_text=req.get("start"), end_text=req.get("end")
        )
        period = self.services.stats.resolve_period(kind, req.get("start"), req.get("end"))
        shops = self.services.stats.platform_shops(conn, account, period)
        return Response.html(pages_admin.platform_stats_page(
            account, stats=stats, shops=shops, flash=req.get("msg"), tone=req.get("tone")
        ))

    def handle_logs(self, conn: Any, req: Request) -> Response:
        """操作日志查询（四类角色可见范围不同）。"""
        account = self._require_login(req)
        if account.role == Role.CUSTOMER:
            raise Forbidden("顾客请在订单详情中查看与自己相关的记录")
        scope = LogScope(
            target_no=req.get("target_no"),
            date_from=_day_start(req.get("date_from")),
            date_to=_day_end(req.get("date_to")),
            limit=self.services.settings.log_page_size,
            offset=(max(1, int(req.get("page", "1"))) - 1)
            * self.services.settings.log_page_size,
        )
        log_type = req.get("log_type")
        if log_type in LOG_TYPE_LABELS:
            scope.log_types = (log_type,)
        rows, total = self.services.audit.query(conn, account, scope)
        page_size = self.services.settings.log_page_size
        return Response.html(pages_admin.logs_page(
            account, rows=rows, total=total, page=int(req.get("page", "1")),
            pages=max(1, (total + page_size - 1) // page_size),
            filters={"target_no": req.get("target_no"), "log_type": log_type,
                     "date_from": req.get("date_from"), "date_to": req.get("date_to")},
            flash=req.get("msg"), tone=req.get("tone"),
        ))

    # ------------------------------------------------------------------
    # JSON 接口
    # ------------------------------------------------------------------
    def handle_api_health(self, conn: Any, req: Request) -> Response:
        """健康检查。"""
        return Response.json({"ok": True, "service": "campus-bite", "version": "1.0"})

    def handle_api_menu(self, conn: Any, req: Request) -> Response:
        """菜品查询接口。"""
        shops = repo.shops_all(conn)
        shop_id = int(req.get("shop_id") or shops[0]["id"])
        menu = self.services.catalog.menu(
            conn, shop_id, keyword=req.get("keyword"),
            in_stock=req.get("in_stock") == "1",
        )
        payload = []
        for group, dishes in menu["groups"].items():
            payload.append({
                "category": group,
                "dishes": [{
                    "id": row["id"], "name": row["name"],
                    "min_price": f'{row["min_price_cents"] / 100:.2f}',
                    "stock": row["total_stock"],
                    "available": bool(row["available_specs"]),
                    "specs": [{"id": spec["id"], "name": spec["name"],
                               "price": f'{spec["price_cents"] / 100:.2f}',
                               "stock": spec["stock"], "sold_out": bool(spec["sold_out"])}
                              for spec in row["specs"]],
                } for row in dishes],
            })
        return Response.json({"ok": True, "shop_id": shop_id, "groups": payload})

    def handle_api_orders(self, conn: Any, req: Request) -> Response:
        """订单列表接口（按角色可见范围）。"""
        account = self._require_login(req)
        data = self.services.order.list_orders(
            conn, account, statuses=(req.get("status"),) if req.get("status") else (),
            page=int(req.get("page", "1")),
        )
        return Response.json({
            "ok": True, "total": data["total"], "page": data["page"],
            "orders": [{
                "order_no": row["order_no"], "status": row["status"],
                "total": f'{row["total_cents"] / 100:.2f}',
                "shop": row["shop_name"], "created_at": row["created_at"],
            } for row in data["orders"]],
        })

    def handle_api_order(self, conn: Any, req: Request) -> Response:
        """订单详情接口。"""
        account = self._require_login(req)
        detail = self.services.order.detail(conn, account, req.params["order_no"])
        order = detail["order"]
        return Response.json({
            "ok": True,
            "order_no": order["order_no"],
            "status": order["status"],
            "total": money(order["total_cents"]),
            "items": [{"name": row["dish_name"], "spec": row["spec_name"],
                       "qty": row["qty"], "unit": money(row["unit_price_cents"])}
                      for row in detail["items"]],
            "ledger": [{"event": row["event"], "to": row["to_status"],
                        "at": row["created_at"]} for row in detail["ledger"]],
            "address": detail["address"],
            "phone": detail["phone"],
        })

    def handle_api_logs(self, conn: Any, req: Request) -> Response:
        """日志接口。"""
        account = self._require_login(req)
        scope = LogScope(limit=self.services.settings.log_page_size)
        rows, total = self.services.audit.query(conn, account, scope)
        return Response.json({
            "ok": True, "total": total,
            "logs": [{"type": row["log_type"], "actor": row["actor_role"],
                      "target": row["target_no"], "at": row["created_at"]}
                     for row in rows],
        })

    def handle_api_stats(self, conn: Any, req: Request) -> Response:
        """统计接口（商家看本店，管理员看全平台）。"""
        account = self._require_login(req)
        if account.role == Role.ADMIN:
            stats = self.services.stats.platform_stats(conn, account,
                                                       kind=req.get("period", "week"))
        else:
            stats = self.services.stats.shop_stats(conn, account,
                                                   kind=req.get("period", "week"))
        return Response.json({
            "ok": True, "period": stats.period.label,
            "net": stats.net_yuan, "paid": stats.paid_yuan, "refund": stats.refund_yuan,
            "orders": stats.order_total, "cancel_rate": stats.cancel_rate_text,
            "avg_accept": stats.accept_text, "avg_delivery": stats.delivery_text,
            "cutoff": stats.cutoff_text,
        })


def _to_cents(text: str | None) -> int | None:
    """把界面输入的"元"转成分，非法或非有限值返回 None。"""
    if not text:
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return int(round(value * 100))


def _new_key() -> str:
    """生成幂等键。"""
    return secrets.token_hex(8)


def _day_start(text: str) -> str:
    """日期 → 当天 00:00（北京时间）的 UTC 字符串。"""
    if not text:
        return ""
    try:
        start = parse_date(text)
        return day_bounds(start, start)[0]
    except Exception:  # pylint: disable=broad-except - 查询参数容错
        return ""


def _day_end(text: str) -> str:
    """日期 → 次日 00:00（北京时间）的 UTC 字符串。"""
    if not text:
        return ""
    try:
        end = parse_date(text)
        return day_bounds(end, end)[1]
    except Exception:  # pylint: disable=broad-except - 查询参数容错
        return ""


class Handler(BaseHTTPRequestHandler):
    """把 http.server 的请求接到 App 上。"""

    server_version = "CampusBite/1.0"
    server: "Server"

    def do_GET(self) -> None:  # noqa: N802 - 标准库约定的方法名
        """处理 GET。"""
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802 - 标准库约定的方法名
        """处理 POST。"""
        self._handle("POST")
    def _handle(self, method: str) -> None:
        """解析请求、分发、写回响应。"""
        parsed = urllib.parse.urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self.send_error(HTTPStatus.BAD_REQUEST, "Content-Length 格式不正确")
            return
        if length < 0:
            self.send_error(HTTPStatus.BAD_REQUEST, "Content-Length 不能为负数")
            return
        if length > MAX_REQUEST_BODY:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大")
            return
        try:
            raw = self.rfile.read(length).decode("utf-8") if length else ""
        except UnicodeDecodeError:
            self.send_error(HTTPStatus.BAD_REQUEST, "请求体不是有效的 UTF-8")
            return
        request = Request(
            method=method,
            path=urllib.parse.unquote(parsed.path),
            query={key: values[0] for key, values in
                   urllib.parse.parse_qs(parsed.query).items()},
            form={key: values[0] for key, values in urllib.parse.parse_qs(raw).items()},
            cookies=_parse_cookies(self.headers.get("Cookie", "")),
            ip=self.client_address[0],
        )
        response = self.server.app.dispatch(request)
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.end_headers()
        if response.body:
            self.wfile.write(response.body)

    def log_message(self, format: str, *args: Any) -> None:
        """静音访问日志，避免控制台被请求刷屏。"""
        return


def _parse_cookies(header: str) -> dict[str, str]:
    """解析 Cookie 头。"""
    result = {}
    for chunk in header.split(";"):
        if "=" in chunk:
            key, value = chunk.split("=", 1)
            result[key.strip()] = value.strip()
    return result


class Server(ThreadingHTTPServer):
    """带 App 引用的 HTTP 服务器。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app: App) -> None:
        super().__init__(address, Handler)
        self.app = app


def _scheduler(services: Services, stop: threading.Event) -> None:
    """后台定时任务：每 20 秒扫一次超时（演示用，真实部署由独立任务进程执行）。"""
    while not stop.wait(20):
        try:
            services.run_jobs()
        except Exception:  # pylint: disable=broad-except - 任务失败不影响服务
            continue


def serve(services: Services, host: str = "127.0.0.1", port: int = 8000,
          with_jobs: bool = True) -> None:
    """启动服务，阻塞直到 Ctrl+C。"""
    app = App(services)
    server = Server((host, port), app)
    stop = threading.Event()
    thread = None
    if with_jobs:
        thread = threading.Thread(target=_scheduler, args=(services, stop), daemon=True)
        thread.start()
    print(f"校园食刻已启动：http://{host}:{port}")
    print("演示账号：顾客 13900000002 / 商家 13900000001 / "
          "配送 13900000004 / 管理员 13800000000，密码 campus123")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        stop.set()
        server.server_close()
