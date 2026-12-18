# ESBMC 形式化验证

- 工具：ESBMC 8.9.0 64-bit Windows（`esbmc-windows.zip`）。
- 目标函数：`domain/money.py::parse_qty`（购物车数量解析，0～99 边界）。
- 原因：项目的运行时依赖是 `sqlite3`、`http.server`、`decimal`、`dataclasses`、
  `enum.StrEnum`；ESBMC-Python 8.9 对 `decimal`（`Decimal()` 非静态参数）和 `StrEnum`
  不支持，无法直接验证服务层。选取唯一不依赖这些模块、又有明确安全边界的纯函数
  做形式化验证，其余代码交给 Pylint/Bandit/大模型与测试。

## 转换方式

`build_harness.py` 用 AST 从 `project/domain/money.py` 定位 `MAX_QTY` 与 `parse_qty`，
逐字复制函数体到 harness，仅把入参注解从 `str | int` 收窄为 `int`（ESBMC 的联合类型
建模在字符串分支上展开过慢），并把 `ValidationError` 换为同名最小异常桩。
函数体内所有判断（`int()`、`< 0`、`> MAX_QTY`）未改。

## 验证属性

1. 任意 `raw ∈ [0, 99]`，`parse_qty(raw) == raw` 且返回值仍在区间内；
2. 任意 `raw < 0`，必须抛 `ValidationError`；
3. 任意 `raw > 99`，必须抛 `ValidationError`；
4. 边界点 `raw = 100`，必须抛 `ValidationError`。

`nondet_int()` 让 ESBMC 对 `raw` 做符号执行，覆盖所有 32 位整数路径。

## 结果

- 原始 harness：`** 0 of 19 properties failed, 19 passed`，`VERIFICATION SUCCESSFUL`。
- 变异测试：把 `if qty > MAX_QTY:` 放宽为 `if qty > MAX_QTY + 1:`，同一个 harness
  立即得到 `1 of 16 properties failed`、`VERIFICATION FAILED`，失败属性为
  `verify_boundary` 的 `assert raised`，说明 ESBMC 确实能检出边界缺陷而不是“空跑”。
- 项目上的 TP/FP：0/0（未报告缺陷）；这不等于“无缺陷”，而是“已覆盖的纯函数
  范围无违例”。完整的工具能力对比见报告 2.4 节。

## 复现

```powershell
python build_harness.py
esbmc.exe harness_parse_qty.py
esbmc.exe harness_parse_qty_mutant.py
```
