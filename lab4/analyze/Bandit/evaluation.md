# Bandit 评估

- 版本：Bandit 1.9.4。
- 命令：`python -m bandit -r config.py run.py domain application infrastructure presentation -f json -o report.json`
- 运行对象：`lab4-planted`（2f0ed79）与最终修复版 `6aeba29`。

## 结果（原始告警，按“测试用例/行”逐条统计）

| 运行 | 原始告警 | TP | FP | 去重后真实缺陷 | 误报率 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 植入版 2f0ed79 | 29 | 9 | 20 | 5 | 69.0% |
| 最终版 6aeba29 | 24 | 4 | 20 | 2 类演示凭据 | 83.3% |

植入版 9 条 TP 的构成为：

- `B608` 2 条（`repositories.py:92/97`）= P2 SQL 注入；
- `B105` 1 条（`config.py:14`）= P4 硬编码支付密钥；
- `B301` + `B403` 2 条（`idempotency.py:42/14`）= P5 不安全反序列化；
- `B106` 3 条（`run.py:54/57/60`）+ `B105` 1 条（`seed.py:18`）= 演示口令。

最终版保留的 4 条 TP 只是演示脚本/种子数据里的 `campus123`，已在 README 文档化，
属于“低风险、已知、接受”的演示凭据；不是本轮要修的生产凭据。

## 误报原因

20 条 FP 中 17 条是 `B608`：项目的动态 SQL 只拼接**代码内白名单表名/列名**
（`WHITELIST`、字段常量），所有值都用 `?` 绑定。Bandit 的规则只看“f-string 进
SQL”，不理解白名单，因此把“表名可配置”误判为注入。其余 3 条：

- `B105` `account_service.py:63`：键名 `token_version` 命中 password 关键词，值 `1` 是版本号；
- `B112` `server.py:1224`：后台定时任务故意 `try/except/continue`，单轮失败不影响下一轮；
- `B105` `seed.py:71`：同样是 `token_version` 的 `1`。

## 能力边界

Bandit 能稳定发现“模式化”的安全 API 误用（SQL 字符串拼接、`pickle.loads`、
硬编码凭据），对 5 个植入缺陷检出 3 个（P2/P4/P5）；但它不理解数据流、不分析
None 解引用与资源泄漏，对白名单 SQL 的误报率很高。建议在 CI 中固定配置
`--skip B608` 或对白名单 SQL 加 `# nosec B608` 并说明理由，而不是直接关闭整个工具。
