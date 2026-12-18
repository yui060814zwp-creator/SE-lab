"""金额工具：内部一律以"分"为整数存储，避免浮点误差。

REQ-004 规定单价必须大于 0 且不超过 9999 元；REQ-006 的小计等于单价乘数量，
因此所有金额运算都基于整数分，只在展示时格式化为两位小数。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from domain.errors import ValidationError

MAX_PRICE_CENTS = 999_900
MAX_QTY = 99


def to_cents(value: str | int | Decimal) -> int:
    """把元（字符串、整数或 Decimal）转换为分，拒绝非法与浮点尾差。"""
    if isinstance(value, bool):
        raise ValidationError("金额格式不正确")
    if isinstance(value, int):
        return value * 100
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError("金额格式不正确，请输入数字") from exc
    if not amount.is_finite():
        raise ValidationError("金额格式不正确，请输入有限的数字")
    try:
        quantized = amount.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValidationError("金额格式不正确，请输入有限的数字") from exc
    if amount != quantized:
        raise ValidationError("金额最多保留两位小数")
    return int(amount * 100)


def yuan(cents: int) -> str:
    """把分格式化为带两位小数的元，用于界面展示。"""
    return f"{cents / 100:.2f}"


def parse_price(text: str) -> int:
    """校验并解析菜品规格单价（REQ-004 异常情况 1）。"""
    cents = to_cents(text)
    if cents <= 0:
        raise ValidationError("价格必须大于 0")
    if cents > MAX_PRICE_CENTS:
        raise ValidationError("价格不能超过 9999 元")
    return cents


def parse_qty(raw: str | int) -> int:
    """校验购物车行数量：1~99（0 表示移除，由调用方处理）。"""
    try:
        qty = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("数量必须是整数") from exc
    if qty < 0:
        raise ValidationError("数量不能为负数")
    if qty > MAX_QTY:
        raise ValidationError(f"单行数量不能超过 {MAX_QTY} 份")
    return qty
