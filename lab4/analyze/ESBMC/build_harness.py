"""从项目源码提取纯函数 parse_qty，生成 ESBMC 可验证的独立 harness。

ESBMC-Python 目前不支持 decimal / sqlite3 / dataclasses / StrEnum 等模块，
因此选取不依赖这些模块的 domain.money.parse_qty 做形式化验证。这里用 AST
定位并原样复制函数体，不手工改写逻辑；验证的属性写在 harness 末尾。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "project"
MONEY = ROOT / "domain" / "money.py"
OUT = Path(__file__).resolve().parent


def extract(source: str) -> tuple[str, str]:
    """返回（MAX_QTY 赋值源码, parse_qty 函数源码）。"""
    tree = ast.parse(source)
    lines = source.splitlines()
    constant = ""
    function = ""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "MAX_QTY" for target in node.targets
        ):
            constant = ast.get_source_segment(source, node) or ""
        if isinstance(node, ast.FunctionDef) and node.name == "parse_qty":
            start = node.lineno - 1
            end = node.end_lineno or node.lineno
            function = "\n".join(lines[start:end])
    if not constant or not function:
        raise RuntimeError("未找到 MAX_QTY 或 parse_qty")
    return constant, function


HEADER = '''"""ESBMC-Python 形式化验证 harness（自动生成，请勿手工修改）。

来源：project/domain/money.py 的 MAX_QTY 与 parse_qty，函数体逐字复制。
ESBMC 不支持 decimal/sqlite3 等模块，因此用最小 ValidationError 桩替代依赖；
为适配 ESBMC 的联合类型建模，入参注解从 str | int 收窄为 int，函数体未改。
"""


class ValidationError(Exception):
    """与 domain.errors.ValidationError 同名的最小异常桩。"""


'''

VERIFY = '''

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
'''


def main() -> int:
    source = MONEY.read_text(encoding="utf-8")
    constant, function = extract(source)
    function = function.replace("raw: str | int", "raw: int")
    harness = HEADER + constant + "\n\n" + function + VERIFY
    (OUT / "harness_parse_qty.py").write_text(harness, encoding="utf-8")

    # 变异版本：把上界检查放松 1，用于证明 ESBMC 能检出真实缺陷
    mutated = function.replace("if qty > MAX_QTY:", "if qty > MAX_QTY + 1:")
    if mutated == function:
        raise RuntimeError("变异失败：未找到上界检查")
    (OUT / "harness_parse_qty_mutant.py").write_text(
        HEADER + constant + "\n\n" + mutated + VERIFY, encoding="utf-8"
    )
    print("wrote", OUT / "harness_parse_qty.py")
    print("wrote", OUT / "harness_parse_qty_mutant.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
