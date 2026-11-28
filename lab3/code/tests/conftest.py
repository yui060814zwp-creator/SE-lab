"""pytest 公共夹具：临时库 + 可拨动时钟 + 沙盒支付渠道 + 四类已登录账号。

设计意图：
1. 每个用例一份独立的 SQLite 临时文件（tmp_path），互不污染，
   也避免多个用例共享 :memory: 连接时的假成功；
2. 用 FixedClock 组装 Services，让"15 分钟未支付关闭""3 分钟提醒、
   5 分钟自动取消""10 分钟未取餐提醒"这类规则无需真实等待即可验证；
3. 用 SandboxGateway 组装支付渠道，回调验签走真实的 HMAC，不做桩；
4. 演示数据只来自 infrastructure.seed（唯一允许的直插来源），
   其余场景全部通过应用服务的公开方法构造，故 helper 里
   "下单→支付→接单→出餐→指派→取餐→送达"是一条条服务调用。
"""

from __future__ import annotations

# 先补 sys.path 再导入项目模块，这是 pytest 直接运行脚本的常规做法
# pylint: disable=wrong-import-position

import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:  # 允许用 pytest 脚本直接运行（不依赖当前工作目录）
    sys.path.insert(0, str(CODE_ROOT))

from application.container import Services  # noqa: E402
from config import Settings  # noqa: E402
from domain.enums import DeliveryType, Role  # noqa: E402
from domain.models import Account  # noqa: E402
from infrastructure import repositories as repo  # noqa: E402
from infrastructure.clock import FixedClock  # noqa: E402
from infrastructure.db import Database  # noqa: E402
from infrastructure.payment_gateway import SandboxGateway  # noqa: E402

# 固定"现在"：北京时间 2026-05-20 12:00，避开跨日边界，便于按自然日断言统计
START = datetime(2026, 5, 20, 4, 0, tzinfo=timezone.utc)
DEMO_PASSWORD = "campus123"

PHONE_CUSTOMER = "13900000002"       # 周文朋
PHONE_CUSTOMER2 = "13900000003"      # 李同学
PHONE_MERCHANT = "13900000001"       # 胡陟邦
PHONE_RIDER = "13900000004"          # 王骑手
PHONE_RIDER2 = "13900000005"         # 陈骑手
PHONE_ADMIN = "13800000000"          # 平台管理员

# 演示菜品：(菜品名, 规格名) -> 价格 / 库存，断言价格快照与库存时使用
DISH_RICE = "梅菜肉饼饭"
DISH_LUROU = "卤肉饭"
DISH_DUMPLING = "手工水饺"
DISH_DRINK = "酸梅汤"


class Env:
    """一份测试环境：库、配置、时钟、渠道、服务容器与已登录账号。"""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.settings = Settings(
            db_path=str(tmp_path / "campus_bite_test.db"),
            pay_secret="test-pay-secret",
            token_secret="test-token-secret",
        )
        self.db = Database(self.settings.db_path)
        self.clock = FixedClock(START)
        self.gateway = SandboxGateway(self.settings.pay_secret)
        self.services = Services(self.db, self.settings, clock=self.clock,
                                 gateway=self.gateway)
        self.services.bootstrap(with_seed=True)
        self.tokens: dict[str, str] = {}
        self._spec_ids: dict[tuple[str, str], int] = {}
        self._shop_id: int | None = None
        with self.session() as conn:
            self.customer = self._login(conn, PHONE_CUSTOMER)
            self.merchant = self._login(conn, PHONE_MERCHANT)
            self.rider = self._login(conn, PHONE_RIDER)
            self.admin = self._login(conn, PHONE_ADMIN)
            # 其余两位只作为"另一位顾客/骑手"参与越权与并发用例，不必走登录
            self.customer2 = self._account(conn, PHONE_CUSTOMER2)
            self.rider2 = self._account(conn, PHONE_RIDER2)
        self.accounts: dict[str, Account] = {
            "customer": self.customer,
            "merchant": self.merchant,
            "rider": self.rider,
            "admin": self.admin,
        }

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------
    def _login(self, conn: Any, phone: str) -> Account:
        """走真实登录接口，顺带把会话令牌与登录日志一起产出。"""
        result = self.services.account.login(conn, phone=phone, password=DEMO_PASSWORD)
        self.tokens[phone] = result.token
        return result.account

    @staticmethod
    def _account(conn: Any, phone: str) -> Account:
        """按手机号直接取账号快照（不产生登录会话）。"""
        row = repo.account_by_phone(conn, phone)
        if row is None:
            raise LookupError(f"演示账号不存在：{phone}")
        return Account.from_row(row)

    @contextmanager
    def session(self, write: bool = True) -> Iterator[Any]:
        """一个请求级事务；异常会整体回滚（与表现层一致）。"""
        with self.services.session(write=write) as conn:
            yield conn

    def service_with(self, *, gateway: Any = None, clock: Any = None,
                     settings: Settings | None = None) -> Services:
        """在同一份库上再装配一套服务，用于替换支付渠道等依赖。"""
        return Services(
            self.db,
            settings or self.settings,
            clock=clock or self.clock,
            gateway=gateway or self.gateway,
        )

    def failing_refund_service(self) -> Services:
        """退款必然失败的渠道：用于验证"退款失败进人工队列、订单停在已取消"。"""
        return self.service_with(
            gateway=SandboxGateway(self.settings.pay_secret, fail_refund=True)
        )

    def now_text(self) -> str:
        """当前（被固定住的）UTC 时间字符串，与库里的写法一致。"""
        return self.clock.now().astimezone(timezone.utc).isoformat(timespec="seconds")

    # ------------------------------------------------------------------
    # 只读查询
    # ------------------------------------------------------------------
    def spec_id(self, dish_name: str = DISH_RICE, spec_name: str = "小份") -> int:
        """按（菜品名, 规格名）取规格 id，避免硬编码自增主键。"""
        key = (dish_name, spec_name)
        if key not in self._spec_ids:
            with self.session(write=False) as conn:
                row = repo.one(
                    conn,
                    "SELECT sp.id FROM specs sp JOIN dishes d ON d.id = sp.dish_id"
                    " WHERE d.name = ? AND sp.name = ?",
                    key,
                )
            if row is None:
                raise LookupError(f"演示数据里没有规格：{dish_name}/{spec_name}")
            self._spec_ids[key] = int(row["id"])
        return self._spec_ids[key]

    def dish_id(self, dish_name: str = DISH_RICE) -> int:
        """按名称取菜品 id。"""
        with self.session(write=False) as conn:
            row = repo.one(conn, "SELECT id FROM dishes WHERE name = ?", (dish_name,))
        if row is None:
            raise LookupError(f"演示数据里没有菜品：{dish_name}")
        return int(row["id"])

    def category_id(self, name: str = "主食") -> int:
        """按名称取当前店铺的分类 id。"""
        with self.session(write=False) as conn:
            row = repo.one(conn, "SELECT id FROM categories WHERE shop_id = ? AND name = ?",
                           (self.shop_id, name))
        if row is None:
            raise LookupError(f"演示数据里没有分类：{name}")
        return int(row["id"])

    @property
    def shop_id(self) -> int:
        """演示店铺 id（seed 只建一家店）。"""
        if self._shop_id is None:
            with self.session(write=False) as conn:
                row = repo.one(conn, "SELECT id FROM shops ORDER BY id LIMIT 1")
            if row is None:
                raise LookupError("演示数据里没有店铺")
            self._shop_id = int(row["id"])
        return self._shop_id

    def spec_stock(self, spec_id: int) -> int:
        """规格当前库存。"""
        with self.session(write=False) as conn:
            row = repo.spec_by_id(conn, spec_id)
        if row is None:
            raise LookupError(f"规格不存在：{spec_id}")
        return int(row["stock"])

    def address_id(self, customer: Account | None = None, index: int = 0) -> int:
        """顾客地址 id，默认取第一条（默认地址在前）。"""
        with self.session(write=False) as conn:
            rows = repo.addresses_of(conn, (customer or self.customer).id)
        if not rows:
            raise LookupError("该顾客没有收货地址")
        return int(rows[index]["id"])

    def pick_code(self, delivery_no: str) -> str:
        """配送单取餐码（骑手取餐必须带对）。"""
        with self.session(write=False) as conn:
            row = repo.delivery_by_no(conn, delivery_no)
        if row is None:
            raise LookupError(f"配送单不存在：{delivery_no}")
        return str(row["pick_code"])

    def order_row(self, order_no: str) -> Any:
        """订单行，便于断言状态与快照字段。"""
        with self.session(write=False) as conn:
            row = repo.order_by_no(conn, order_no)
        if row is None:
            raise LookupError(f"订单不存在：{order_no}")
        return row

    def delivery_row(self, delivery_no: str) -> Any:
        """配送单行。"""
        with self.session(write=False) as conn:
            row = repo.delivery_by_no(conn, delivery_no)
        if row is None:
            raise LookupError(f"配送单不存在：{delivery_no}")
        return row

    def count(self, table: str, where: str = "", params: tuple = ()) -> int:
        """计数，用于"只生成一单/只扣一次"这类断言。"""
        sql = f"SELECT COUNT(*) FROM {table}" + (f" WHERE {where}" if where else "")
        with self.session(write=False) as conn:
            return int(repo.scalar(conn, sql, params))

    def log_types(self) -> set[str]:
        """库里已落盘的全部日志类型。"""
        with self.session(write=False) as conn:
            rows = repo.many(conn, "SELECT DISTINCT log_type FROM operation_logs")
        return {str(row["log_type"]) for row in rows}

    def logs(self, *, target_no: str = "", log_type: str = "",
             actor_id: int | None = None) -> list[Any]:
        """按对象编号／类型／操作人过滤操作日志，按写入顺序返回。"""
        sql = "SELECT * FROM operation_logs WHERE 1 = 1"
        params: list[Any] = []
        if target_no:
            sql += " AND target_no = ?"
            params.append(target_no)
        if log_type:
            sql += " AND log_type = ?"
            params.append(log_type)
        if actor_id is not None:
            sql += " AND actor_id = ?"
            params.append(actor_id)
        with self.session(write=False) as conn:
            return repo.many(conn, sql + " ORDER BY id", tuple(params))

    def ledger_of(self, order_no: str) -> list[Any]:
        """订单状态流水（只追加），按写入顺序返回。"""
        with self.session(write=False) as conn:
            order = repo.order_by_no(conn, order_no)
            assert order is not None
            return repo.ledger_of_order(conn, int(order["id"]))

    def refund_of(self, order_no: str) -> Any:
        """订单的退款单，没有则返回 None。"""
        with self.session(write=False) as conn:
            order = repo.order_by_no(conn, order_no)
            assert order is not None
            return repo.refund_by_order(conn, int(order["id"]))

    def delivery_of(self, order_no: str) -> Any:
        """订单的配送单，没有则返回 None。"""
        with self.session(write=False) as conn:
            order = repo.order_by_no(conn, order_no)
            assert order is not None
            return repo.delivery_by_order(conn, int(order["id"]))

    def notifications(self, user_id: int, title: str = "") -> list[Any]:
        """某账号收到的站内通知，可按标题过滤。"""
        with self.session(write=False) as conn:
            rows = repo.notifications_of(conn, user_id, limit=50)
        return [row for row in rows if not title or str(row["title"]) == title]

    # ------------------------------------------------------------------
    # 场景构造：购物车与下单
    # ------------------------------------------------------------------
    def clear_cart(self, customer: Account | None = None) -> None:
        """清空购物车。"""
        with self.session() as conn:
            self.services.cart.clear(conn, customer or self.customer)

    def add_to_cart(self, spec_id: int, qty: int = 1,
                    customer: Account | None = None) -> None:
        """加购一行。"""
        with self.session() as conn:
            self.services.cart.add(conn, customer or self.customer, spec_id, qty)

    def submit(self, *, key: str | None = None, customer: Account | None = None,
               address_id: int | None = None,
               delivery_type: str = DeliveryType.DELIVERY,
               remark: str = "") -> Any:
        """提交订单（购物车内容由调用方先放好），返回 SubmitResult。"""
        customer = customer or self.customer
        if address_id is None and str(delivery_type) != DeliveryType.PICKUP:
            address_id = self.address_id(customer)
        with self.session() as conn:
            return self.services.order.submit(
                conn, customer,
                idempotency_key=key or f"key-{uuid4().hex[:10]}",
                address_id=address_id,
                delivery_type=delivery_type,
                remark=remark,
            )

    def pay(self, order_no: str, customer: Account | None = None) -> dict:
        """走沙盒支付（真实签名 + 真实回调），订单进入待接单。"""
        with self.session() as conn:
            return self.services.payment.sandbox_pay(conn, customer or self.customer, order_no)

    def unpaid_order(self, *, spec: tuple[str, str] = (DISH_RICE, "小份"),
                     qty: int = 1, customer: Account | None = None,
                     key: str | None = None,
                     delivery_type: str = DeliveryType.DELIVERY) -> str:
        """构造一笔"待支付"订单，返回订单号。"""
        customer = customer or self.customer
        self.clear_cart(customer)
        self.add_to_cart(self.spec_id(*spec), qty, customer)
        return self.submit(key=key, customer=customer,
                           delivery_type=delivery_type).order_no

    def paid_order(self, *, spec: tuple[str, str] = (DISH_RICE, "小份"),
                   qty: int = 1, customer: Account | None = None,
                   key: str | None = None,
                   delivery_type: str = DeliveryType.DELIVERY,
                   remark: str = "") -> str:
        """构造一笔"已支付"（待接单）订单，返回订单号。"""
        customer = customer or self.customer
        self.clear_cart(customer)
        self.add_to_cart(self.spec_id(*spec), qty, customer)
        result = self.submit(key=key, customer=customer, delivery_type=delivery_type,
                             remark=remark)
        self.pay(result.order_no, customer)
        return result.order_no

    # ------------------------------------------------------------------
    # 场景构造：履约与配送
    # ------------------------------------------------------------------
    def accept(self, order_no: str, merchant: Account | None = None) -> Any:
        """商家接单（待接单 → 制作中）。"""
        with self.session() as conn:
            return self.services.fulfillment.accept(conn, merchant or self.merchant, order_no)

    def serve(self, order_no: str, merchant: Account | None = None) -> str:
        """商家出餐，返回配送单号。"""
        with self.session() as conn:
            served = self.services.fulfillment.serve(
                conn, merchant or self.merchant, order_no
            )
        return str(served["delivery_no"])

    def deliverable(self, *, spec: tuple[str, str] = (DISH_RICE, "小份"), qty: int = 1,
                    customer: Account | None = None) -> tuple[str, str]:
        """构造"待配送"订单并出餐，返回（订单号, 配送单号）。"""
        order_no = self.paid_order(spec=spec, qty=qty, customer=customer)
        self.accept(order_no)
        return order_no, self.serve(order_no)

    def grab(self, delivery_no: str, rider: Account | None = None) -> dict:
        """配送人员抢单。"""
        with self.session() as conn:
            return self.services.delivery.grab(conn, rider or self.rider, delivery_no)

    def pick(self, delivery_no: str, rider: Account | None = None) -> dict:
        """用正确取餐码取餐。"""
        rider = rider or self.rider
        code = self.pick_code(delivery_no)
        with self.session() as conn:
            return self.services.delivery.pick(conn, rider, delivery_no, code)

    def deliver(self, delivery_no: str, rider: Account | None = None) -> dict:
        """点送达。"""
        with self.session() as conn:
            return self.services.delivery.deliver(conn, rider or self.rider, delivery_no)

    def assigned(self, *, rider: Account | None = None,
                 spec: tuple[str, str] = (DISH_RICE, "小份"),
                 qty: int = 1) -> tuple[str, str]:
        """构造"已接单（已指派骑手）"的配送单，返回（订单号, 配送单号）。"""
        order_no, delivery_no = self.deliverable(spec=spec, qty=qty)
        self.grab(delivery_no, rider)
        return order_no, delivery_no

    def picked(self, *, rider: Account | None = None,
               spec: tuple[str, str] = (DISH_RICE, "小份"),
               qty: int = 1) -> tuple[str, str]:
        """构造"已取餐（配送中）"的配送单，返回（订单号, 配送单号）。"""
        order_no, delivery_no = self.assigned(rider=rider, spec=spec, qty=qty)
        self.pick(delivery_no, rider)
        return order_no, delivery_no

    def completed(self, *, rider: Account | None = None,
                  spec: tuple[str, str] = (DISH_RICE, "小份"),
                  qty: int = 1) -> tuple[str, str]:
        """构造一笔完整走完的订单，返回（订单号, 配送单号）。"""
        order_no, delivery_no = self.picked(rider=rider, spec=spec, qty=qty)
        self.deliver(delivery_no, rider)
        return order_no, delivery_no

    # ------------------------------------------------------------------
    # 场景构造：第二家店与其他账号
    # ------------------------------------------------------------------
    def new_account(self, phone: str, role: str, name: str = "") -> Account:
        """注册一个新账号（走真实注册接口）。"""
        with self.session() as conn:
            return self.services.account.register(
                conn, phone=phone, password=DEMO_PASSWORD, role=role, name=name
            )

    def second_shop(self) -> dict[str, int]:
        """第二家店与它的一道菜。

        平台没有"新建店铺"的公开服务（店铺由运营在初始化时建立），
        因此这里用仓储插入建店与菜品，其余步骤仍走服务层；
        仅用于验证"跨店约束"与"跨店越权"两类用例。
        """
        merchant2 = self.new_account("13700000001", Role.MERCHANT, "第二商家")
        with self.session() as conn:
            shop_id = repo.insert(conn, "shops", {
                "merchant_id": merchant2.id,
                "name": "第二食堂",
                "address": "西门外 3 号铺",
                "phone": "13700000001",
                "open_time": "09:00",
                "close_time": "21:00",
                "status": "open",
                "radius_km": 3.0,
                "lat": 32.06,
                "lng": 118.80,
                "forced_open": 1,
                "review_status": "approved",
                "created_at": self.now_text(),
            })
            category_id = repo.insert(conn, "categories", {
                "shop_id": shop_id, "name": "主食", "sort": 1,
            })
            dish_id = repo.insert(conn, "dishes", {
                "shop_id": shop_id,
                "category_id": category_id,
                "name": "第二家牛肉面",
                "intro": "",
                "image": "",
                "listed": 1,
                "created_at": self.now_text(),
            })
            spec_id = repo.insert(conn, "specs", {
                "dish_id": dish_id, "name": "标准份", "price_cents": 900,
                "stock": 20, "sold_out": 0,
            })
        return {
            "merchant_id": merchant2.id,
            "shop_id": shop_id,
            "category_id": category_id,
            "dish_id": dish_id,
            "spec_id": spec_id,
        }


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    """每个用例一份全新库与四类已登录账号。"""
    return Env(tmp_path)
