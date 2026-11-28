"""订单状态机（对应实验二图 9 与表 7，REQ-021 的 15 条转换）。

设计要点：
1. 转换表是唯一裁决点，任何模块都不能自行改订单状态，只能提交事件；
2. 每个事件声明允许的角色，越权与非法转换分别抛出 403 与 409；
3. 转换表可被静态检查（可达性、死状态），见 dead_end_states()。
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.enums import OrderEvent, OrderStatus, Role
from domain.errors import Forbidden, IllegalTransition

SYSTEM = Role.SYSTEM


@dataclass(frozen=True)
class Transition:
    """一条转换规则。"""

    source: OrderStatus
    event: OrderEvent
    target: OrderStatus
    roles: frozenset[str]
    label: str


def _tr(source: OrderStatus, event: OrderEvent, target: OrderStatus,
        roles: frozenset[str], label: str) -> tuple[tuple[str, str], Transition]:
    """构造转换表条目，键为（原状态，事件）。"""
    return (str(source), str(event)), Transition(source, event, target, roles, label)


_ALLOWED_SYSTEM = frozenset({SYSTEM})
_ALLOWED_MERCHANT = frozenset({Role.MERCHANT})
_ALLOWED_CUSTOMER = frozenset({Role.CUSTOMER})
_ALLOWED_RIDER = frozenset({Role.RIDER})
_ALLOWED_ASSIGN = frozenset({Role.MERCHANT, Role.RIDER, SYSTEM})
# 到店自取单没有配送人员，由系统按商家的"顾客已取餐"确认代记送达（REQ-010 自取路径）
_ALLOWED_DELIVER = frozenset({Role.RIDER, SYSTEM})

TRANSITIONS: dict[tuple[str, str], Transition] = dict(
    [
        _tr(OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_SUCCESS,
            OrderStatus.PENDING_ACCEPT, _ALLOWED_SYSTEM, "支付回调成功"),
        _tr(OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_TIMEOUT,
            OrderStatus.CLOSED, _ALLOWED_SYSTEM, "超时 15 分钟未支付"),
        _tr(OrderStatus.PENDING_PAYMENT, OrderEvent.CUSTOMER_CANCEL,
            OrderStatus.CLOSED, _ALLOWED_CUSTOMER, "顾客主动取消"),
        _tr(OrderStatus.PENDING_ACCEPT, OrderEvent.MERCHANT_ACCEPT,
            OrderStatus.PREPARING, _ALLOWED_MERCHANT, "商家接单"),
        _tr(OrderStatus.PENDING_ACCEPT, OrderEvent.MERCHANT_REJECT,
            OrderStatus.CANCELLED, _ALLOWED_MERCHANT, "商家拒单"),
        _tr(OrderStatus.PENDING_ACCEPT, OrderEvent.ACCEPT_TIMEOUT,
            OrderStatus.CANCELLED, _ALLOWED_SYSTEM, "超时 5 分钟未接单"),
        _tr(OrderStatus.PENDING_ACCEPT, OrderEvent.CUSTOMER_CANCEL_PENDING_ACCEPT,
            OrderStatus.CANCELLED, _ALLOWED_CUSTOMER, "顾客取消"),
        _tr(OrderStatus.PREPARING, OrderEvent.MERCHANT_SERVE,
            OrderStatus.PENDING_DELIVERY, _ALLOWED_MERCHANT, "商家出餐"),
        _tr(OrderStatus.PREPARING, OrderEvent.MERCHANT_AGREE_CANCEL,
            OrderStatus.CANCELLED, _ALLOWED_MERCHANT, "商家同意取消申请"),
        _tr(OrderStatus.PENDING_DELIVERY, OrderEvent.DELIVERY_ASSIGNED,
            OrderStatus.DELIVERING, _ALLOWED_ASSIGN, "配送单分配成功"),
        _tr(OrderStatus.DELIVERING, OrderEvent.RIDER_DELIVERED,
            OrderStatus.COMPLETED, _ALLOWED_DELIVER, "配送人员点送达"),
        _tr(OrderStatus.DELIVERING, OrderEvent.DELIVERY_FAILED,
            OrderStatus.CANCELLED, _ALLOWED_RIDER, "配送失败"),
        _tr(OrderStatus.CANCELLED, OrderEvent.REFUND_SUCCESS,
            OrderStatus.REFUNDED, _ALLOWED_SYSTEM, "退款回执成功"),
        _tr(OrderStatus.PENDING_DELIVERY, OrderEvent.MERCHANT_CANCEL,
            OrderStatus.CANCELLED, _ALLOWED_MERCHANT, "商家取消（无人可派）"),
        _tr(OrderStatus.PENDING_DELIVERY, OrderEvent.CUSTOMER_CANCEL_AGREED,
            OrderStatus.CANCELLED, _ALLOWED_MERCHANT, "顾客申请取消经商家同意"),
    ]
)

TERMINAL_STATES = frozenset(
    {OrderStatus.COMPLETED, OrderStatus.REFUNDED, OrderStatus.CLOSED}
)

# 订单进入"已取消"后由退款单继续推进资金状态，订单本身不再变化以外的事件
REFUNDABLE_CANCELLED = frozenset({OrderStatus.CANCELLED})


def is_terminal(status: str) -> bool:
    """终态不可再变更（REQ-021 异常情况 3）。"""
    return str(status) in TERMINAL_STATES


def transition(status: str, event: str, role: str) -> OrderStatus:
    """校验角色与转换规则，返回目标状态。

    先查规则再判角色：未定义的转换一律 409，避免通过 403 反推
    某状态是否存在某事件（REQ-002 不泄露）。
    """
    rule = TRANSITIONS.get((str(status), str(event)))
    if rule is None:
        raise IllegalTransition(f"不允许的状态转换：{status} 收到事件 {event}")
    if str(role) not in rule.roles:
        raise Forbidden(f"{role} 无权对订单执行{rule.label}")
    return rule.target


def target_state(status: str, event: str) -> OrderStatus | None:
    """只查目标状态，不校验角色（用于幂等判重）。"""
    rule = TRANSITIONS.get((str(status), str(event)))
    return rule.target if rule else None


def events_of(status: str, role: str) -> list[Transition]:
    """列出某角色在当前状态下可执行的事件，用于界面按钮。"""
    return [
        rule
        for (source, _), rule in TRANSITIONS.items()
        if source == str(status) and str(role) in rule.roles
    ]


def reachable_states(start: str = OrderStatus.PENDING_PAYMENT) -> set[str]:
    """从初始状态做广度遍历，得到可达状态集合。"""
    seen = {str(start)}
    queue = [str(start)]
    while queue:
        current = queue.pop()
        for (source, _), rule in TRANSITIONS.items():
            if source == current and str(rule.target) not in seen:
                seen.add(str(rule.target))
                queue.append(str(rule.target))
    return seen


def dead_end_states() -> list[str]:
    """找出"只能进入、没有出口、且不是终态"的状态。

    这是实验二 D04 用过的检查，代码里保留为可执行断言，
    需求或转换表被改动后能立刻发现死状态。
    """
    return [
        status
        for status in reachable_states()
        if status not in TERMINAL_STATES
        and not any(source == status for source, _ in TRANSITIONS)
    ]


def ensure_state_machine_valid() -> None:
    """启动时自检：所有状态可达，且没有非终态死状态。"""
    problems = dead_end_states()
    if problems:
        raise RuntimeError(f"状态机存在死状态：{problems}")
    unreachable = set(OrderStatus) - reachable_states()
    unknown = {str(item) for item in unreachable}
    # 已退款只能由"已取消"进入，已关闭只能由"待支付"进入，均在可达集合内
    if unknown:
        raise RuntimeError(f"存在不可达状态：{sorted(unknown)}")
