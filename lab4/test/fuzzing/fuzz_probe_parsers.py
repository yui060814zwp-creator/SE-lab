"""用 Hypothesis 对金额解析器做属性模糊测试，打印最小失败用例。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))

from hypothesis import given, settings, strategies as st  # noqa: E402

from domain.errors import ValidationError  # noqa: E402
from domain.money import parse_price  # noqa: E402
from presentation.server import _to_cents  # noqa: E402

TARGET = sys.argv[2] if len(sys.argv) > 2 else "money"


if TARGET == "money":
    @given(st.text(max_size=20))
    @settings(max_examples=500, deadline=None, database=None)
    def probe(text: str) -> None:
        try:
            parse_price(text)
        except ValidationError:
            return
else:
    @given(st.text(max_size=20))
    @settings(max_examples=500, deadline=None, database=None)
    def probe(text: str) -> None:
        value = _to_cents(text)
        assert value is None or isinstance(value, int)


print("target:", TARGET)
probe()
print("no unexpected exception")
