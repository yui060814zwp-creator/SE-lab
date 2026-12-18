# 植入缺陷矩阵（提交 2f0ed79）

| 编号 | 缺陷 | CWE | 位置 | 触发/证据 | Pylint | Bandit | DeepSeek | ESBMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P1 | 文件句柄未关闭 | CWE-404 | `presentation/server.py:258` | `handle = open(target, "rb")` 后只 `read()` | R1732 | — | 检出 | 不在范围 |
| P2 | 账号搜索 SQL 注入 | CWE-89 | `infrastructure/repositories.py:92,97` | `f"... LIKE '{like}' ..."` | — | B608 | 检出 | 不在范围 |
| P3 | 菜品不存在时 None 下标 | CWE-476 | `application/catalog_service.py:44` | `dish["shop_id"]` 前无 None 判断 | — | — | 检出 | 不在范围 |
| P4 | 支付密钥硬编码 | CWE-798 | `config.py:14,37` | `PAY_SECRET = "sandbox-secret-2026"` 且绕过环境变量 | — | B105 | 检出 | 不在范围 |
| P5 | 幂等 payload 不安全反序列化 | CWE-502 | `infrastructure/idempotency.py:14,42,58` | `pickle.loads(base64.b64decode(raw))` | — | B301/B403 | 检出 | 不在范围 |

结论：静态规则工具各有所长——Pylint 适合资源/风格，Bandit 适合安全 API 模式；
大语言模型对 5/5 全部检出，但需要人工复核；ESBMC 只能覆盖纯函数子集，其价值在于
给出“所有输入”的证明而非广覆盖。三者互补，不能互相替代。
