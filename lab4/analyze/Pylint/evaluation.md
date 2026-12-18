# Pylint 评估

- 版本：Pylint 4.1.4（astroid 4.3.4），项目配置文件 `project/.pylintrc`。
- 命令：`python -m pylint --rcfile=.pylintrc config.py run.py domain application infrastructure presentation tests --score=y --reports=n`
- 运行对象：`lab4-planted`（2f0ed79）与最终修复版 `6aeba29`。

## 结果

| 运行 | 告警数 | TP | FP | 说明 |
| --- | ---: | ---: | ---: | --- |
| 项目配置 @ 植入版 | 1 | 1 | 0 | 唯一告警 `R1732` 命中 P1 资源泄漏 |
| 项目配置 @ 最终版 | 0 | 0 | 0 | 评分 10.00/10 |
| Pylint 默认配置 @ 植入版 | 94 | 1 | 93 | 其余为 `too-many-*`、`invalid-name`、`too-many-lines` 等风格建议 |

## 误报讨论

默认配置下的 93 条几乎全部是“设计/风格偏好”——例如 `Settings` 的 23 个配置项、
`Order` 聚合根 25 个快照字段、`http.server` 强制的 `do_GET` 命名。它们不是缺陷，
但如果不做配置，会把真正重要的 1 条资源泄漏淹没在噪声里。项目 `.pylintrc` 关闭了
`too-many-*`、`duplicate-code`、`fixme`，并放宽 `do_*` 命名，因此最终改由配置换取
信噪比：告警 1 条、全部为真。

## 能力边界

Pylint 不做 taint/SQL 分析、不分析 `sqlite3.Row` 可能的 None，也不识别 pickle 与
硬编码密钥；对 5 个植入缺陷只检出 P1（1/5）。它的定位是风格、导入、未使用变量、
资源管理等“代码卫生”，适合放进开发者本地与 CI 的快速门禁，不适合作为安全扫描的
唯一工具。
