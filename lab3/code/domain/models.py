"""领域实体（对应实验二图 2、图 3 的类图）。

每个实体是一个不可变意义的 dataclass 快照，字段与库表列一一对应；
状态变更不修改实例，而是由应用服务写入新的行并追加状态流水，
这样"状态流水只追加"（REQ-021）不会被对象层面的偷懒赋值破坏。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, TypeVar

T = TypeVar("T")


def _build(cls: type[T], row: Any) -> T:
    """按 dataclass 字段名从 sqlite3.Row 构造实例。"""
    names = {item.name for item in fields(cls)}
    return cls(**{key: row[key] for key in row.keys() if key in names})


@dataclass
class Account:
    """账号：手机号唯一，角色在注册时确定（REQ-001）。"""

    id: int
    phone: str
    name: str
    role: str
    salt: str
    password_hash: str
    status: str
    failed_attempts: int
    locked_until: str | None
    token_version: int
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Account:
        """从查询结果构造。"""
        return _build(cls, row)

    @property
    def is_active(self) -> bool:
        """账号是否可用（未被平台停用）。"""
        return self.status == "active"


@dataclass
class Shop:
    """店铺：营业状态挂在这里，因为同一商家可有多家店且互不联动（REQ-003）。"""

    id: int
    merchant_id: int
    name: str
    address: str
    phone: str
    open_time: str
    close_time: str
    status: str
    radius_km: float
    lat: float
    lng: float
    forced_open: int
    review_status: str
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Shop:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Category:
    """菜品分类。"""

    id: int
    shop_id: int
    name: str
    sort: int

    @classmethod
    def from_row(cls, row: Any) -> Category:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Dish:
    """菜品：展示价为可选规格中的最低价（REQ-004）。"""

    id: int
    shop_id: int
    category_id: int
    name: str
    intro: str
    image: str
    listed: int
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Dish:
        """从查询结果构造。"""
        return _build(cls, row)

    @property
    def is_listed(self) -> bool:
        """是否已上架。"""
        return bool(self.listed)


@dataclass
class Spec:
    """规格：价格与库存都挂在规格上。"""

    id: int
    dish_id: int
    name: str
    price_cents: int
    stock: int
    sold_out: int

    @classmethod
    def from_row(cls, row: Any) -> Spec:
        """从查询结果构造。"""
        return _build(cls, row)

    @property
    def available(self) -> bool:
        """是否可售：未标售罄且库存大于 0。"""
        return not self.sold_out and self.stock > 0


@dataclass
class CartItem:
    """购物车项：按"用户 + 规格"唯一，并记录加购时单价用于改价比对。"""

    id: int
    customer_id: int
    shop_id: int
    dish_id: int
    spec_id: int
    qty: int
    price_cents_at_add: int
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> CartItem:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Address:
    """收货地址：默认地址唯一，最多 10 条（REQ-020）。"""

    id: int
    customer_id: int
    contact: str
    phone: str
    detail: str
    is_default: int
    lat: float
    lng: float
    distance_km: float
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Address:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Order:
    """订单聚合根：金额、地址与联系人都存快照（REQ-006）。"""

    id: int
    order_no: str
    customer_id: int
    shop_id: int
    status: str
    total_cents: int
    delivery_fee_cents: int
    delivery_type: str
    remark: str
    address_snapshot: str
    contact_snapshot: str
    phone_snapshot: str
    idempotency_key: str
    created_at: str
    paid_at: str | None
    accepted_at: str | None
    served_at: str | None
    delivered_at: str | None
    cancelled_at: str | None
    cancel_reason: str | None
    cancel_by: str | None
    refund_done_at: str | None
    voided: int
    void_reason: str | None
    accept_reminded_at: str | None

    @classmethod
    def from_row(cls, row: Any) -> Order:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class OrderItem:
    """订单明细：名称、规格名与单价都是下单时的快照，改价不影响它。"""

    id: int
    order_id: int
    dish_id: int
    spec_id: int
    dish_name: str
    spec_name: str
    unit_price_cents: int
    qty: int
    amount_cents: int

    @classmethod
    def from_row(cls, row: Any) -> OrderItem:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Payment:
    """支付单：渠道交易号唯一，用于回调幂等（REQ-007）。"""

    id: int
    order_id: int
    channel: str
    channel_txn_no: str
    amount_cents: int
    status: str
    created_at: str
    paid_at: str | None

    @classmethod
    def from_row(cls, row: Any) -> Payment:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Refund:
    """退款单：失败时进人工队列，订单停留在已取消（REQ-011）。"""

    id: int
    order_id: int
    payment_id: int
    refund_no: str
    amount_cents: int
    status: str
    reason: str
    created_at: str
    done_at: str | None
    fail_reason: str | None

    @classmethod
    def from_row(cls, row: Any) -> Refund:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Delivery:
    """配送单：与订单 1:1，任一时刻只能被一名配送人员持有（REQ-009）。"""

    id: int
    order_id: int
    delivery_no: str
    rider_id: int | None
    status: str
    pick_code: str
    created_at: str
    assigned_at: str | None
    picked_at: str | None
    delivered_at: str | None
    fail_reason: str | None
    overdue_notified_at: str | None
    void_reason: str | None

    @classmethod
    def from_row(cls, row: Any) -> Delivery:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class LedgerEntry:
    """订单状态流水：只追加，不修改、不删除（REQ-021）。"""

    id: int
    order_id: int
    from_status: str
    to_status: str
    event: str
    actor_id: int
    actor_role: str
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> LedgerEntry:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class OperationLog:
    """操作日志：17 类，与业务同事务写入（REQ-019）。"""

    id: int
    actor_id: int
    actor_role: str
    log_type: str
    target_type: str
    target_no: str
    before_json: str
    after_json: str
    ip: str
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> OperationLog:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Notification:
    """站内通知：支付成功、催接单、到店超时、退款结果（M10）。"""

    id: int
    user_id: int
    order_no: str
    title: str
    body: str
    created_at: str
    read_at: str | None

    @classmethod
    def from_row(cls, row: Any) -> Notification:
        """从查询结果构造。"""
        return _build(cls, row)


@dataclass
class Session:
    """登录会话：服务端保存，支持强制下线（REQ-017）。"""

    token: str
    account_id: int
    expires_at: str
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Session:
        """从查询结果构造。"""
        return _build(cls, row)
