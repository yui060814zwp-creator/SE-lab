# 软件分析记录

本目录保存实验四“软件分析”部分的全部原始结果与评估。

## 实验对象与提交

| 提交 | 标签 | 说明 |
| --- | --- | --- |
| `3a20f8b` | — | 从实验三复制项目基线 |
| `2f0ed79` | `lab4-planted` | 植入 5 个缺陷（P1～P5），用于工具评测 |
| `6aeba29` | `lab4-fixed` | 修复植入缺陷与 11 个真实缺陷，补测试与 CI |

原始项目：`https://github.com/yui060814zwp-creator/SE-lab`。

## 工具清单

| 目录 | 工具 | 版本 | 作用 |
| --- | --- | --- | --- |
| `Pylint/` | Pylint | 4.1.4 | 代码风格、资源管理、静态错误 |
| `Bandit/` | Bandit | 1.9.4 | 安全模式扫描（CWE） |
| `DeepSeek/` | DeepSeek 代码审查助手 | 本会话模型 | 跨文件语义、业务规则、需求一致性 |
| `ESBMC/` | ESBMC | 8.9.0 | 对纯函数 `parse_qty` 做有界模型检验 |

## 植入缺陷与工具检出矩阵

| 编号 | CWE | 位置（植入版） | Pylint | Bandit | DeepSeek | ESBMC |
| --- | --- | --- | :---: | :---: | :---: | :---: |
| P1 资源泄漏 | CWE-404 | `presentation/server.py:258` | ✅ R1732 | — | ✅ | 不在范围 |
| P2 SQL 注入 | CWE-89 | `infrastructure/repositories.py:92` | — | ✅ B608 | ✅ | 不在范围 |
| P3 None 解引用 | CWE-476 | `application/catalog_service.py:44` | — | — | ✅ | 不在范围 |
| P4 硬编码密钥 | CWE-798 | `config.py:14` | — | ✅ B105 | ✅ | 不在范围 |
| P5 不安全反序列化 | CWE-502 | `infrastructure/idempotency.py:42` | — | ✅ B301 | ✅ | 不在范围 |

“不在范围”不是“漏报”，而是 ESBMC 只验证了不依赖 `decimal`/`sqlite3`/`StrEnum`
的 `parse_qty`；详见 `ESBMC/README.md`。每个工具最多检查 5 个缺陷报告；
`true_positive.json` / `false_positive.json` 为抽样记录，完整原始报告见各目录。

## 量化结果

| 工具 | 原始报告 | TP | FP | 说明 |
| --- | ---: | ---: | ---: | --- |
| Pylint（项目配置，植入版） | 1 | 1 | 0 | 仅 R1732 |
| Pylint（默认配置，植入版） | 94 | 1 | 93 | 风格/设计噪声 |
| Bandit（植入版） | 29 | 9 | 20 | 去重后 5 个真实缺陷，检出 3 个植入缺陷 |
| DeepSeek（植入版） | 19 | 16 | 3 | 检出全部 5 个植入缺陷 |
| ESBMC（原始 harness） | 0 | 0 | 0 | 19 条属性全部通过；变异版本 1 条失败 |

## 文件格式

`true_positive.json` / `false_positive.json` 采用手册要求的编号对象格式
（`CWE`、`name`、`File`、`Line`、`At`），并补充 `rule`、`commit`、`reason`/`why`、
`fix_commit` 等审计字段。`planted_defects.json` 汇总 5 个植入缺陷及每个工具的
检出情况。
