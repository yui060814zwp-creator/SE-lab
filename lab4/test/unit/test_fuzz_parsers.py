"""模糊测试（Hypothesis 属性模糊）：输入解析器不得泄漏非业务异常。

Atheris / AFL++ 在 Windows + Python 3.12 上不可用（Atheris 只有 manylinux wheel，
源码构建也失败），因此用 Hypothesis 对输入解析边界做属性模糊测试，并保留
确定性的 INF 复现用例。CI 中作为回归测试运行。
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

from domain.errors import ValidationError
from domain.money import parse_price, parse_qty, to_cents
from presentation.server import _to_cents


@given(st.text(max_size=24))
@settings(max_examples=200, deadline=None)
def test_parse_price_accepts_only_domain_errors(text: str) -> None:
    """任意文本输入：要么返回整数分，要么抛出 ValidationError。"""
    try:
        parse_price(text)
    except ValidationError:
        pass


@given(st.text(max_size=24))
@settings(max_examples=200, deadline=None)
def test_to_cents_accepts_only_domain_errors(text: str) -> None:
    """任意文本输入：不能泄漏 decimal.InvalidOperation 等未捕获异常。"""
    try:
        to_cents(text)
    except ValidationError:
        pass


@given(st.integers(min_value=-10**6, max_value=10**6))
@settings(max_examples=200, deadline=None)
def test_parse_qty_result_is_bounded(raw: int) -> None:
    """任意整数输入：合法结果必须落在 0..99，否则抛出 ValidationError。"""
    try:
        value = parse_qty(raw)
    except ValidationError:
        return
    assert 0 <= value <= 99


@given(st.text(max_size=24))
@settings(max_examples=200, deadline=None)
def test_http_amount_filter_returns_int_or_none(text: str) -> None:
    """查询串金额过滤：非法/非有限输入返回 None，不能抛出异常。"""
    value = _to_cents(text)
    assert value is None or isinstance(value, int)


def test_fuzz_regression_inf_is_rejected() -> None:
    """模糊测试发现的最小反例：INF / NaN 会让旧实现抛 InvalidOperation/OverflowError。"""
    for text in ("INF", "Infinity", "-INF", "NaN", "sNaN", "1e999999"):
        with pytest.raises(ValidationError):
            to_cents(text)
        with pytest.raises(ValidationError):
            parse_price(text)
        assert _to_cents(text) is None
