"""领域枚举：角色、各类状态、领域事件与日志类型。

枚举值直接落库（小写字符串），中文显示名集中在本模块，
避免"界面一套词、数据库一套词"造成口径漂移。
"""

from enum import StrEnum


class Role(StrEnum):
    """四类人类角色，外加一个由定时任务与回调使用的系统角色。"""

    CUSTOMER = "customer"
    MERCHANT = "merchant"
    RIDER = "rider"
    ADMIN = "admin"
    SYSTEM = "system"


ROLE_LABELS: dict[str, str] = {
    Role.CUSTOMER: "顾客",
    Role.MERCHANT: "商家",
    Role.RIDER: "配送人员",
    Role.ADMIN: "平台管理员",
    Role.SYSTEM: "系统",
}


class OrderStatus(StrEnum):
    """订单状态（REQ-021 表中共 9 个不同状态）。"""

    PENDING_PAYMENT = "pending_payment"
    PENDING_ACCEPT = "pending_accept"
    PREPARING = "preparing"
    PENDING_DELIVERY = "pending_delivery"
    DELIVERING = "delivering"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"
    CLOSED = "closed"


ORDER_STATUS_LABELS: dict[str, str] = {
    OrderStatus.PENDING_PAYMENT: "待支付",
    OrderStatus.PENDING_ACCEPT: "待接单",
    OrderStatus.PREPARING: "制作中",
    OrderStatus.PENDING_DELIVERY: "待配送",
    OrderStatus.DELIVERING: "配送中",
    OrderStatus.COMPLETED: "已完成",
    OrderStatus.CANCELLED: "已取消",
    OrderStatus.REFUNDED: "已退款",
    OrderStatus.CLOSED: "已关闭",
}

# 状态标签的配色语义：待处理橙、进行中蓝、成功绿、失败红（实验二 4.1 规范）
ORDER_STATUS_TONE: dict[str, str] = {
    OrderStatus.PENDING_PAYMENT: "warn",
    OrderStatus.PENDING_ACCEPT: "warn",
    OrderStatus.PREPARING: "info",
    OrderStatus.PENDING_DELIVERY: "info",
    OrderStatus.DELIVERING: "info",
    OrderStatus.COMPLETED: "ok",
    OrderStatus.CANCELLED: "danger",
    OrderStatus.REFUNDED: "danger",
    OrderStatus.CLOSED: "muted",
}


class OrderEvent(StrEnum):
    """REQ-021 转换表中的 15 个触发事件。"""

    PAY_SUCCESS = "pay_success"
    PAY_TIMEOUT = "pay_timeout"
    CUSTOMER_CANCEL = "customer_cancel"
    MERCHANT_ACCEPT = "merchant_accept"
    MERCHANT_REJECT = "merchant_reject"
    ACCEPT_TIMEOUT = "accept_timeout"
    CUSTOMER_CANCEL_PENDING_ACCEPT = "customer_cancel_pending_accept"
    MERCHANT_SERVE = "merchant_serve"
    MERCHANT_AGREE_CANCEL = "merchant_agree_cancel"
    DELIVERY_ASSIGNED = "delivery_assigned"
    RIDER_DELIVERED = "rider_delivered"
    DELIVERY_FAILED = "delivery_failed"
    REFUND_SUCCESS = "refund_success"
    MERCHANT_CANCEL = "merchant_cancel"
    CUSTOMER_CANCEL_AGREED = "customer_cancel_agreed"


class ShopStatus(StrEnum):
    """营业中／休息中／暂停接单三态（REQ-003）。"""

    OPEN = "open"
    RESTING = "resting"
    PAUSED = "paused"


SHOP_STATUS_LABELS: dict[str, str] = {
    ShopStatus.OPEN: "营业中",
    ShopStatus.RESTING: "休息中",
    ShopStatus.PAUSED: "暂停接单",
}


class DeliveryType(StrEnum):
    """配送方式：配送上门或到店自取。"""

    DELIVERY = "delivery"
    PICKUP = "pickup"


class DeliveryStatus(StrEnum):
    """配送单状态（REQ-009、REQ-010）。"""

    WAITING = "waiting"
    ASSIGNED = "assigned"
    PICKED = "picked"
    DELIVERED = "delivered"
    FAILED = "failed"
    VOID = "void"


DELIVERY_STATUS_LABELS: dict[str, str] = {
    DeliveryStatus.WAITING: "待接单",
    DeliveryStatus.ASSIGNED: "已接单",
    DeliveryStatus.PICKED: "配送中",
    DeliveryStatus.DELIVERED: "已送达",
    DeliveryStatus.FAILED: "配送失败",
    DeliveryStatus.VOID: "已作废",
}


class PaymentStatus(StrEnum):
    """支付单状态。"""

    PENDING = "pending"
    PAID = "paid"
    REFUNDING = "refunding"
    REFUNDED = "refunded"


class RefundStatus(StrEnum):
    """退款单状态。"""

    REFUNDING = "refunding"
    REFUNDED = "refunded"
    FAILED = "failed"


REFUND_STATUS_LABELS: dict[str, str] = {
    RefundStatus.REFUNDING: "退款中",
    RefundStatus.REFUNDED: "已退款",
    RefundStatus.FAILED: "退款失败（人工处理）",
}


class LogType(StrEnum):
    """REQ-019 要求的 17 类关键操作日志。"""

    LOGIN = "login"
    ORDER_SUBMIT = "order_submit"
    PAY_RESULT = "pay_result"
    ACCEPT = "accept"
    REJECT = "reject"
    SERVE = "serve"
    ASSIGN = "assign"
    PICK = "pick"
    DELIVER = "deliver"
    DELIVER_FAIL = "deliver_fail"
    CANCEL = "cancel"
    REFUND = "refund"
    PRICE_CHANGE = "price_change"
    LIST_TOGGLE = "list_toggle"
    SOLD_OUT = "sold_out"
    ACCOUNT_DISABLE = "account_disable"
    PERMISSION_DENIED = "permission_denied"


LOG_TYPE_LABELS: dict[str, str] = {
    LogType.LOGIN: "登录",
    LogType.ORDER_SUBMIT: "下单",
    LogType.PAY_RESULT: "支付结果确认",
    LogType.ACCEPT: "接单",
    LogType.REJECT: "拒单",
    LogType.SERVE: "出餐",
    LogType.ASSIGN: "分配配送",
    LogType.PICK: "取餐",
    LogType.DELIVER: "送达",
    LogType.DELIVER_FAIL: "配送失败",
    LogType.CANCEL: "取消",
    LogType.REFUND: "退款",
    LogType.PRICE_CHANGE: "改价",
    LogType.LIST_TOGGLE: "上下架",
    LogType.SOLD_OUT: "售罄设置",
    LogType.ACCOUNT_DISABLE: "账号停用",
    LogType.PERMISSION_DENIED: "越权尝试",
}

# 顾客与配送人员只能看到与自己相关的日志类型（REQ-019 可见范围）
CUSTOMER_VISIBLE_LOGS = frozenset(
    {
        LogType.ORDER_SUBMIT,
        LogType.PAY_RESULT,
        LogType.CANCEL,
        LogType.REFUND,
        LogType.LOGIN,
    }
)
RIDER_VISIBLE_LOGS = frozenset(
    {
        LogType.ASSIGN,
        LogType.PICK,
        LogType.DELIVER,
        LogType.DELIVER_FAIL,
        LogType.LOGIN,
    }
)
