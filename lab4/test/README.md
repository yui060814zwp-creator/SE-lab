# 软件测试记录

本目录保存实验四“软件测试”部分的脚本、运行结果与 CI 证据。

## 目录

| 目录 | 内容 |
| --- | --- |
| `coverage/` | 单元测试 + 覆盖率：`report.txt`（终端输出）、`coverage.json`、`pytest.txt` |
| `integration/` | 真实 HTTP 集成测试脚本与运行报告 |
| `fuzzing/` | Hypothesis 属性模糊与 HTTP 黑盒变异模糊的脚本、预修复崩溃、修复后复跑日志 |
| `unit/` | 新增回归测试与模糊回归测试副本、测试收集清单 |
| `ci/` | GitHub Actions 工作流、运行成功截图、运行元数据 |

## 汇总

| 项目 | 结果 |
| --- | --- |
| 测试总数 | 179（原实验三 158 + 本轮 21） |
| 运行环境 | Python 3.12.6，Windows；CI 为 Ubuntu + Python 3.12 |
| 领域/应用层语句覆盖率 | 1747 / 2034 = 85.9%（要求 ≥ 80%） |
| 子功能“订单状态机”覆盖率 | 55 / 57 = 96.5% |
| 集成测试 | 1 组，真实 HTTP 串联 10 个模块，通过 |
| 模糊测试 | Hypothesis 4 个属性 + HTTP 19 个变异用例；预修复发现 14 个异常（13 个 5xx + 1 个路径穿越），修复后 0 |
| CI | `Lab4 CI - pytest and coverage`，push 触发，Success，全部步骤绿色 |

## 复现命令

```powershell
cd ../project
python -m pytest -q
python -m coverage run --source=domain,application -m pytest -q
python -m coverage report -m
python ../test/fuzzing/fuzz_http.py . ..\test\fuzzing\crash_out_final
```

`fuzz_http.py` 在最终版本上应输出 `total=19 crashes=0`；在植入提交 `2f0ed79` 上
输出 `crashes=14`，崩溃用例与响应见 `fuzzing/crashes/http_planted/`。
