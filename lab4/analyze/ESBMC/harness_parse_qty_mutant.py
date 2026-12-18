"""ESBMC-Python 形式化验证 harness（自动生成，请勿手工修改）。

来源：project/domain/money.py 的 MAX_QTY 与 parse_qty，函数体逐字复制。
ESBMC 不支持 decimal/sqlite3 等模块，因此用最小 ValidationError 桩替代依赖；
为适配 ESBMC 的联合类型建模，入参注解从 str | int 收窄为 int，函数体未改。
"""


class ValidationError(Exception):
    """与 domain.errors.ValidationError 同名的最小异常桩。"""


MAX_QTY = 99

def parse_qty(raw: int) -> int:
    """校验购物车行数量：1~99（0 表示移除，由调用方处理）。"""
    try:
        qty = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("数量必须是整数") from exc
    if qty < 0:
        raise ValidationError("数量不能为负数")
    if qty > MAX_QTY + 1:
        raise ValidationError(f"单行数量不能超过 {MAX_QTY} 份")
    return qty

# ---- 验证属性 ------------------------------------------------------------
# 1) 对任意整数 raw，若 0 <= raw <= MAX_QTY，则 parse_qty(raw) 必须返回 raw；
# 2) 若 raw < 0，必须抛 ValidationError；
# 3) 若 raw > MAX_QTY，必须抛 ValidationError。
def verify_valid() -> None:
    raw: int = nondet_int()
    if raw >= 0 and raw <= MAX_QTY:
        value = parse_qty(raw)
        assert value == raw
        assert value >= 0 and value <= MAX_QTY


def verify_negative() -> None:
    raw: int = nondet_int()
    if raw < 0:
        raised = False
        try:
            parse_qty(raw)
        except ValidationError:
            raised = True
        assert raised


def verify_too_large() -> None:
    raw: int = nondet_int()
    if raw > MAX_QTY + 1:
        raised = False
        try:
            parse_qty(raw)
        except ValidationError:
            raised = True
        assert raised


def verify_boundary() -> None:
    # 上界 +1 的点单独覆盖，避免单靠符号执行的大范围测试漏掉边界
    raised = False
    try:
        parse_qty(MAX_QTY + 1)
    except ValidationError:
        raised = True
    assert raised


verify_valid()
verify_negative()
verify_too_large()
verify_boundary()
