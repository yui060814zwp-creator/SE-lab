# 模糊测试记录

## 工具选择

- **Hypothesis 6.177.1**：属性模糊测试（property-based fuzzing），在 CI 中作为
  回归测试运行。目标包括 `domain.money.parse_price/to_cents/parse_qty` 与
  `presentation.server._to_cents`，任意文本输入只允许返回合法值或抛
  `ValidationError`。
- **自研 HTTP 变异模糊器**：`fuzz_http.py` 启动真实服务，以顾客/商家/骑手/管理员
  登录，向 19 个边界请求发送 `abc`、`INF`、`NaN`、`1e999999`、单引号注入、`..\`
  路径穿越等输入，收集 5xx 与静态文件逃逸。

未使用 Atheris / AFL++ 的原因：本机为 Windows + Python 3.12，Atheris 3.x 在 PyPI
只有 `manylinux` wheel，源码构建失败（`Failed building wheel for atheris`）；
AFL++ 需要 C/C++ 目标与编译插桩。手册允许改用其他方式，本项目选择“Hypothesis
属性模糊 + HTTP 黑盒变异”的组合，覆盖输入解析与服务入口两类攻击面。

## 预修复发现（提交 2f0ed79）

| 用例 | 输入 | 现象 | 根因 |
| --- | --- | --- | --- |
| Hypothesis-金额 | `parse_price("INF")` | `decimal.InvalidOperation` 未捕获 | `Decimal.quantize` 未做有限性判断 |
| Hypothesis-HTTP金额 | `_to_cents("INF")` | `OverflowError` | `round(float("INF")*100)` |
| HTTP-case7 | `/shop?price_min=INF` | HTTP 500 | 同上 |
| HTTP-case1 | `/api/menu?shop_id=abc` | HTTP 500 | `int()` 异常进入兜底 |
| HTTP-case12 | `/admin/accounts?keyword=' OR 1=1 -- ` | HTTP 500 | 植入 SQL 注入 |
| HTTP-case16/17 | `/merchant/dish/999999/...` | HTTP 500 | 植入 None 解引用 |
| HTTP-case4 | `/static/..%5cserver.py` | HTTP 200 且返回源码 | 静态目录路径穿越 |

完整的 14 条异常记录见 `crashes/http_planted/`；Hypothesis 的最小反例与堆栈见
`hypothesis_money_planted.txt`、`hypothesis_server_planted.txt`。

## 修复后复跑

- `hypothesis_money_final.txt`、`hypothesis_server_final.txt`：`no unexpected exception`。
- `http_final.log`：`total=19 crashes=0`；非法参数返回 422，越界静态路径返回 404，
  不存在菜品返回 404，SQL 注入载荷返回正常空结果。
- `hypothesis_pytest.txt`：项目内 5 条模糊回归全部通过。

## 最小反例（可手工复现）

修复前在 `project/` 根目录执行：

```python
from domain.money import parse_price
parse_price("INF")      # decimal.InvalidOperation
from presentation.server import _to_cents
_to_cents("INF")        # OverflowError
```

修复后两者分别抛 `domain.errors.ValidationError` 与返回 `None`。
