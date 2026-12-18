"""权限与脱敏策略：把"角色 + 数据归属"双重校验收敛到一处（REQ-002）。

三类检查在这里实现：
1. 角色检查：require_role；
2. 数据归属检查：require_owner（订单等敏感资源用隐藏存在性的 NotFound）；
3. 展示脱敏：手机号中间四位、配送地址的可见期限（REQ-017）。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from domain.enums import ROLE_LABELS, DeliveryStatus, OrderStatus, Role
from domain.errors import Forbidden, NotFound

ADDRESS_VISIBLE_MINUTES = 60
PHONE_IN_TEXT = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")


def require_role(role: str, *allowed: str) -> None:
    """角色不符抛 403，错误信息只说明缺少权限，不回显数据。"""
    if str(role) in {str(item) for item in allowed}:
        return
    need = "、".join(ROLE_LABELS.get(str(item), str(item)) for item in allowed)
    raise Forbidden(f"当前角色无权执行该操作（需要：{need}）")


def require_owner(role: str, actor_id: int, owner_id: int, resource: str = "资源") -> None:
    """数据归属不符抛 403。用于商家访问他店、配送人员访问他单等场景。"""
    if actor_id == owner_id:
        return
    if str(role) == Role.ADMIN:
        # 管理员可查看全平台数据，但不得修改金额与状态（由各服务单独拦截）
        return
    raise Forbidden(f"无权访问其他账号的{resource}")


def hide_if_not_owner(actor_id: int, owner_id: int) -> None:
    """订单类资源统一返回"不存在"，不区分无权限与不存在（REQ-012）。"""
    if actor_id != owner_id:
        raise NotFound("订单不存在")


def mask_phone(phone: str) -> str:
    """手机号脱敏：138****5678。"""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 7:
        return "***"
    return f"{digits[:3]}****{digits[-4:]}"


def mask_phone_in_text(text: str) -> str:
    """把一段文本里的手机号就地脱敏，避免地址快照把手机号带出去（REQ-017）。"""
    return PHONE_IN_TEXT.sub(lambda match: mask_phone(match.group(1)), str(text))


def delivery_address_visible(status: str, delivered_at: str | None,
                             now: datetime) -> bool:
    """完整地址仅在"已接单—配送中"对配送人员可见，送达 1 小时后不可见。"""
    if str(status) in {DeliveryStatus.ASSIGNED, DeliveryStatus.PICKED}:
        return True
    if str(status) == DeliveryStatus.DELIVERED and delivered_at:
        delivered = datetime.fromisoformat(delivered_at)
        return now - delivered <= timedelta(minutes=ADDRESS_VISIBLE_MINUTES)
    return False


def customer_address_visible(status: str) -> bool:
    """顾客自己始终可见自己的地址。"""
    return str(status) in {
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.PENDING_ACCEPT,
        OrderStatus.PREPARING,
        OrderStatus.PENDING_DELIVERY,
        OrderStatus.DELIVERING,
        OrderStatus.COMPLETED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
        OrderStatus.CLOSED,
    }


def ensure_admin_cannot_edit_money(role: str, action: str) -> None:
    """管理员不得直接改金额、支付状态与配送状态（REQ-002）。"""
    if str(role) == Role.ADMIN:
        raise Forbidden(f"管理员不支持{action}，只能走「作废 + 原因」路径")
