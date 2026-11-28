"""领域层测试：订单状态机、金额与数量校验、手机号脱敏、距离计算与权限策略。

这一层不碰数据库，是纯函数与转换表，因此断言尽量写死业务口径：
15 条转换逐条对照实验二的转换表，未定义转换一律 409、角色不符一律 403。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from domain import order_machine
from domain.enums import OrderEvent, OrderStatus, Role
from domain.errors import (
    AppError,
    Conflict,
    Forbidden,
    IllegalTransition,
    NotFound,
    Unauthorized,
    ValidationError,
)
from domain.geo import distance_km, in_range
from domain.money import MAX_QTY, parse_price, parse_qty, to_cents, yuan
from domain.policy import (
    customer_address_visible,
    delivery_address_visible,
    ensure_admin_cannot_edit_money,
    hide_if_not_owner,
    mask_phone,
    require_owner,
    require_role,
)

# 实验二转换表（REQ-021）的 15 条，逐条抄写而非从实现里取，才能发现实现漂移
EXPECTED_TRANSITIONS = [
    (OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_SUCCESS, OrderStatus.PENDING_ACCEPT,
     Role.SYSTEM),
    (OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_TIMEOUT, OrderStatus.CLOSED, Role.SYSTEM),
    (OrderStatus.PENDING_PAYMENT, OrderEvent.CUSTOMER_CANCEL, OrderStatus.CLOSED,
     Role.CUSTOMER),
    (OrderStatus.PENDING_ACCEPT, OrderEvent.MERCHANT_ACCEPT, OrderStatus.PREPARING,
     Role.MERCHANT),
    (OrderStatus.PENDING_ACCEPT, OrderEvent.MERCHANT_REJECT, OrderStatus.CANCELLED,
     Role.MERCHANT),
    (OrderStatus.PENDING_ACCEPT, OrderEvent.ACCEPT_TIMEOUT, OrderStatus.CANCELLED,
     Role.SYSTEM),
    (OrderStatus.PENDING_ACCEPT, OrderEvent.CUSTOMER_CANCEL_PENDING_ACCEPT,
     OrderStatus.CANCELLED, Role.CUSTOMER),
    (OrderStatus.PREPARING, OrderEvent.MERCHANT_SERVE, OrderStatus.PENDING_DELIVERY,
     Role.MERCHANT),
    (OrderStatus.PREPARING, OrderEvent.MERCHANT_AGREE_CANCEL, OrderStatus.CANCELLED,
     Role.MERCHANT),
    (OrderStatus.PENDING_DELIVERY, OrderEvent.DELIVERY_ASSIGNED, OrderStatus.DELIVERING,
     Role.MERCHANT),
    (OrderStatus.DELIVERING, OrderEvent.RIDER_DELIVERED, OrderStatus.COMPLETED, Role.RIDER),
    (OrderStatus.DELIVERING, OrderEvent.DELIVERY_FAILED, OrderStatus.CANCELLED, Role.RIDER),
    (OrderStatus.CANCELLED, OrderEvent.REFUND_SUCCESS, OrderStatus.REFUNDED, Role.SYSTEM),
    (OrderStatus.PENDING_DELIVERY, OrderEvent.MERCHANT_CANCEL, OrderStatus.CANCELLED,
     Role.MERCHANT),
    (OrderStatus.PENDING_DELIVERY, OrderEvent.CUSTOMER_CANCEL_AGREED, OrderStatus.CANCELLED,
     Role.MERCHANT),
]


def test_transition_table_covers_fifteen_rules_exactly() -> None:
    """状态机必须正好是需求里的 15 条转换，键为（原状态, 事件）。"""
    expected_keys = {(str(source), str(event)) for source, event, _, _ in EXPECTED_TRANSITIONS}
    assert len(order_machine.TRANSITIONS) == 15
    assert set(order_machine.TRANSITIONS) == expected_keys


@pytest.mark.parametrize("source,event,target,role", EXPECTED_TRANSITIONS)
def test_every_declared_transition_succeeds(source: str, event: str, target: str,
                                            role: str) -> None:
    """15 条合法转换逐条成功，且目标状态与转换表一致。"""
    rule = order_machine.TRANSITIONS[(str(source), str(event))]
    assert rule.target == target
    assert order_machine.transition(str(source), str(event), str(role)) == target


@pytest.mark.parametrize(
    "source,event",
    [
        (OrderStatus.PENDING_PAYMENT, OrderEvent.MERCHANT_ACCEPT),
        (OrderStatus.PENDING_PAYMENT, OrderEvent.RIDER_DELIVERED),
        (OrderStatus.PENDING_ACCEPT, OrderEvent.PAY_SUCCESS),
        (OrderStatus.PREPARING, OrderEvent.PAY_SUCCESS),
        (OrderStatus.DELIVERING, OrderEvent.MERCHANT_SERVE),
        (OrderStatus.PENDING_DELIVERY, OrderEvent.REFUND_SUCCESS),
        (OrderStatus.COMPLETED, OrderEvent.REFUND_SUCCESS),
        (OrderStatus.CLOSED, OrderEvent.CUSTOMER_CANCEL),
        (OrderStatus.REFUNDED, OrderEvent.MERCHANT_CANCEL),
        (OrderStatus.PENDING_PAYMENT, "not_an_event"),
    ],
)
def test_undeclared_transition_raises_illegal_transition_409(source: str,
                                                             event: str) -> None:
    """未定义的转换一律 409（先查规则再判角色，避免用 403 反推状态）。"""
    with pytest.raises(IllegalTransition) as err:
        order_machine.transition(str(source), str(event), Role.SYSTEM)
    assert err.value.status == 409
    assert err.value.code == "illegal_transition"
    assert str(source) in err.value.message


@pytest.mark.parametrize("terminal", sorted(str(item) for item in order_machine.TERMINAL_STATES))
def test_terminal_states_reject_every_event(terminal: str) -> None:
    """终态（已完成/已退款/已关闭）不接受任何事件，只能靠新单继续业务。"""
    assert order_machine.is_terminal(terminal) is True
    for event in OrderEvent:
        with pytest.raises(IllegalTransition):
            order_machine.transition(terminal, str(event), Role.SYSTEM)


@pytest.mark.parametrize("status", [OrderStatus.PENDING_PAYMENT, OrderStatus.PENDING_ACCEPT,
                                    OrderStatus.PREPARING, OrderStatus.PENDING_DELIVERY,
                                    OrderStatus.DELIVERING, OrderStatus.CANCELLED])
def test_running_states_are_not_terminal(status: str) -> None:
    """非终态不参与"终态不可变"判断，否则流程会被锁死。"""
    assert order_machine.is_terminal(str(status)) is False


@pytest.mark.parametrize(
    "source,event,role",
    [
        (OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_SUCCESS, Role.CUSTOMER),
        (OrderStatus.PENDING_PAYMENT, OrderEvent.PAY_TIMEOUT, Role.ADMIN),
        (OrderStatus.PENDING_PAYMENT, OrderEvent.CUSTOMER_CANCEL, Role.MERCHANT),
        (OrderStatus.PENDING_ACCEPT, OrderEvent.MERCHANT_ACCEPT, Role.RIDER),
        (OrderStatus.PREPARING, OrderEvent.MERCHANT_SERVE, Role.CUSTOMER),
        (OrderStatus.DELIVERING, OrderEvent.RIDER_DELIVERED, Role.MERCHANT),
        (OrderStatus.DELIVERING, OrderEvent.DELIVERY_FAILED, Role.MERCHANT),
        (OrderStatus.CANCELLED, OrderEvent.REFUND_SUCCESS, Role.ADMIN),
    ],
)
def test_role_mismatch_raises_forbidden_403(source: str, event: str, role: str) -> None:
    """转换合法但角色不符时抛 403，且错误信息不回显数据。"""
    with pytest.raises(Forbidden) as err:
        order_machine.transition(str(source), str(event), str(role))
    assert err.value.status == 403
    assert err.value.code == "forbidden"


def test_state_machine_has_no_dead_end_and_all_states_reachable() -> None:
    """9 个状态全部可达，且没有"进得去出不来"的非终态死状态。"""
    assert order_machine.dead_end_states() == []
    order_machine.ensure_state_machine_valid()  # 不抛异常即通过
    assert order_machine.reachable_states() == {str(item) for item in OrderStatus}


def test_target_state_and_events_of_are_pure_lookups() -> None:
    """target_state 不校验角色；events_of 只列出该角色可执行的事件。"""
    assert order_machine.target_state(str(OrderStatus.PENDING_PAYMENT),
                                      str(OrderEvent.PAY_SUCCESS)) == OrderStatus.PENDING_ACCEPT
    assert order_machine.target_state(str(OrderStatus.COMPLETED),
                                      str(OrderEvent.PAY_SUCCESS)) is None

    merchant_events = {str(rule.event) for rule in
                       order_machine.events_of(str(OrderStatus.PENDING_ACCEPT), Role.MERCHANT)}
    assert merchant_events == {str(OrderEvent.MERCHANT_ACCEPT), str(OrderEvent.MERCHANT_REJECT)}

    customer_events = {str(rule.event) for rule in
                       order_machine.events_of(str(OrderStatus.PENDING_ACCEPT), Role.CUSTOMER)}
    assert customer_events == {str(OrderEvent.CUSTOMER_CANCEL_PENDING_ACCEPT)}

    assert order_machine.events_of(str(OrderStatus.COMPLETED), Role.MERCHANT) == []


@pytest.mark.parametrize("text,expected", [
    ("0.01", 1),
    ("18.00", 1800),
    ("18.5", 1850),
    ("9999.00", 999_900),
])
def test_parse_price_accepts_valid_amounts(text: str, expected: int) -> None:
    """合法单价（大于 0、最多两位小数、不超过 9999 元）解析为整数分。"""
    assert parse_price(text) == expected


@pytest.mark.parametrize("text,keyword", [
    ("0", "大于 0"),
    ("0.00", "大于 0"),
    ("-1.00", "大于 0"),
    ("9999.01", "9999"),
    ("18.555", "两位小数"),
    ("abc", "数字"),
    ("", "数字"),
])
def test_parse_price_rejects_out_of_range_values(text: str, keyword: str) -> None:
    """0、负数、超出 9999 元与格式错误都必须按 422 拒绝，并给出可读原因。"""
    with pytest.raises(ValidationError) as err:
        parse_price(text)
    assert err.value.status == 422
    assert keyword in err.value.message


def test_to_cents_and_yuan_round_trip_without_float_drift() -> None:
    """金额统一用整数分：10 次 0.1 元累加不会有浮点误差。"""
    assert to_cents(5) == 500
    assert sum(to_cents("0.10") for _ in range(10)) == 100
    assert yuan(100) == "1.00"
    assert yuan(1850) == "18.50"
    assert yuan(999_900) == "9999.00"
    with pytest.raises(ValidationError):
        to_cents(True)


@pytest.mark.parametrize("raw,expected", [(0, 0), (1, 1), (99, 99), ("7", 7), (MAX_QTY, 99)])
def test_parse_qty_accepts_integer_in_range(raw: object, expected: int) -> None:
    """数量允许 0（表示移除）到 99。"""
    assert parse_qty(raw) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize("raw", [-1, 100, "abc", ""])
def test_parse_qty_rejects_invalid_values(raw: object) -> None:
    """负数、超过 99、非整数一律 422。"""
    with pytest.raises(ValidationError):
        parse_qty(raw)  # type: ignore[arg-type]


@pytest.mark.parametrize("phone,expected", [
    ("13900000002", "139****0002"),
    ("13800000000", "138****0000"),
    ("139-0000-0002", "139****0002"),
    ("12345", "***"),
    ("", "***"),
])
def test_mask_phone_hides_middle_digits(phone: str, expected: str) -> None:
    """手机号脱敏只保留前 3 位与后 4 位，过短的号码整体打码。"""
    assert mask_phone(phone) == expected


def test_geo_distance_is_symmetric_and_matches_seed_address() -> None:
    """球面距离：同点为 0，演示地址约 0.806 km，且与方向无关。"""
    assert distance_km(32.0585, 118.7969, 32.0585, 118.7969) == 0.0
    forward = distance_km(32.0585, 118.7969, 32.0657, 118.7979)
    backward = distance_km(32.0657, 118.7979, 32.0585, 118.7969)
    assert forward == backward
    assert 0.79 <= forward <= 0.82
    assert in_range(32.0585, 118.7969, 32.0657, 118.7979, 3.0) is True
    assert in_range(32.0585, 118.7969, 32.0657, 118.7979, 0.5) is False


def test_app_error_hierarchy_maps_to_fixed_status_codes() -> None:
    """对外错误码固定为 401/403/404/409/422 五类，返回体结构统一。"""
    cases = [
        (Unauthorized("请先登录"), 401, "unauthorized"),
        (Forbidden("无权"), 403, "forbidden"),
        (NotFound("订单不存在"), 404, "not_found"),
        (Conflict("状态已变更"), 409, "conflict"),
        (IllegalTransition("非法转换"), 409, "illegal_transition"),
        (ValidationError("价格必须大于 0"), 422, "invalid_input"),
    ]
    for error, status, code in cases:
        assert isinstance(error, AppError)
        assert error.status == status
        assert error.code == code
        body = error.to_dict()
        assert body["ok"] is False
        assert body["code"] == code
        assert body["message"] == error.message


def test_policy_role_owner_and_admin_guards() -> None:
    """权限策略：角色、归属与"管理员不得改金额"三条红线。"""
    require_role(Role.ADMIN, Role.ADMIN, Role.MERCHANT)  # 不抛异常
    with pytest.raises(Forbidden) as err:
        require_role(Role.CUSTOMER, Role.ADMIN)
    assert "平台管理员" in err.value.message

    require_owner(Role.MERCHANT, 7, 7)
    require_owner(Role.ADMIN, 1, 2)  # 管理员可看全平台
    with pytest.raises(Forbidden) as err:
        require_owner(Role.MERCHANT, 1, 2, "店铺")
    assert "其他账号的店铺" in err.value.message

    hide_if_not_owner(3, 3)
    with pytest.raises(NotFound) as err:
        hide_if_not_owner(3, 4)
    assert err.value.status == 404

    with pytest.raises(Forbidden) as err:
        ensure_admin_cannot_edit_money(Role.ADMIN, "修改金额")
    assert "作废" in err.value.message
    ensure_admin_cannot_edit_money(Role.MERCHANT, "修改金额")


def test_delivery_address_visibility_follows_status_and_one_hour_window() -> None:
    """完整地址只对"已接单/配送中"的骑手可见，送达 1 小时后关闭。"""
    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    assert delivery_address_visible("assigned", None, now) is True
    assert delivery_address_visible("picked", None, now) is True
    assert delivery_address_visible("waiting", None, now) is False
    assert delivery_address_visible("void", None, now) is False
    assert delivery_address_visible("delivered", None, now) is False
    within = (now - timedelta(minutes=30)).isoformat(timespec="seconds")
    expired = (now - timedelta(minutes=90)).isoformat(timespec="seconds")
    assert delivery_address_visible("delivered", within, now) is True
    assert delivery_address_visible("delivered", expired, now) is False


def test_customer_always_sees_own_address() -> None:
    """顾客自己的地址在任何订单状态下都可见（含已取消、已退款）。"""
    assert all(customer_address_visible(str(status)) for status in OrderStatus)
