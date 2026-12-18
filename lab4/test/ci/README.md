# GitHub Actions CI

- 工作流名称：`Lab4 CI - pytest and coverage`
- 触发事件：`push`（`main` 分支，路径 `lab4/project/**` 或 `.github/workflows/ci.yml`）
- 运行记录：<https://github.com/yui060814zwp-creator/SE-lab/actions/runs/50213483413>
- 提交：`6aeba29`（`lab4: 修复植入与评审缺陷，补充回归/集成/模糊测试和 CI`）
- 结论：Success（总耗时 1m 7s，作业 `Python 3.12 tests` 44s）
- 步骤：Checkout → Set up Python 3.12 → Install dependencies → Byte-compile source →
  Run unit, integration and fuzz tests → Report coverage（全部绿色）
- 截图：`actions_success.png`（上：运行摘要，显示触发事件 push、工作流名称与 Success；
  下：作业步骤全部绿色对勾）；原始截图另存 `actions_run.png`、`actions_job.png`。
- 机器可读元数据：`run_info.json`；工作流原文：`ci.yml`。
