# 校园食刻 · 外卖点餐与配送系统

实验三「软件实现与构建」的 Python 实现。系统按实验二的四层架构组织，覆盖实验一
REQ-001 ~ REQ-025 中 22 条已确认需求，包含顾客、商家、配送人员、平台管理员四个角色。

## 运行环境

- Python 3.12（只用标准库，无第三方运行依赖）
- 数据存储：SQLite（首次启动自动建库，文件在 `data/campus_bite.db`）

## 快速开始

```bash
cd code
python run.py serve                 # 启动 Web 服务：http://127.0.0.1:8000
python run.py demo                  # 命令行跑一遍下单→支付→接单→出餐→抢单→送达
python run.py seed --history        # 重建演示数据，并补齐近一周订单
python run.py jobs                  # 手动跑一次超时扫描任务
```

`demo` 会在 `data/campus_bite.db` 上累加订单（每次换一个幂等键），
想回到初始状态用 `python run.py seed` 重建数据。

演示账号（密码均为 `campus123`）：

| 角色 | 手机号 |
| --- | --- |
| 顾客 | 13900000002 |
| 商家 | 13900000001 |
| 配送人员 | 13900000004 |
| 平台管理员 | 13800000000 |

`serve` 会同时启动一个后台线程，每 20 秒执行一次定时任务：15 分钟未支付关单、
5 分钟未接单自动取消、10 分钟未取餐提醒。

## 目录结构

```
code/
├── run.py                 启动入口（serve / demo / seed / jobs）
├── config.py              超时阈值、支付渠道、分页等配置
├── .pylintrc              代码风格检查配置
├── domain/                领域层：实体、订单状态机、权限策略、金额与错误码
├── application/           应用层：M1~M12 共 13 个应用服务与装配容器
├── infrastructure/        基础设施层：SQLite 仓储、幂等键、支付适配、时钟、种子数据
├── presentation/          表现层：HTTP 路由、页面渲染、JSON 接口、样式表
├── tests/                 单元测试（pytest）
└── data/                  运行时生成的数据库文件（不入库）
```

## 质量检查

```bash
python -m compileall -q .           # 语法编译
python -m pytest -q                 # 单元测试
python -m pylint --rcfile=.pylintrc config.py run.py domain application infrastructure presentation tests
```

## 与实验二的对应

| 实验二产物 | 代码落点 |
| --- | --- |
| 包图（四层） | `domain/ application/ infrastructure/ presentation/` |
| 类图（交易域、账号商品域） | `domain/models.py`、`infrastructure/repositories.py` |
| 状态图（9 状态 / 15 转换） | `domain/order_machine.py` |
| 时序图（下单—支付—回调） | `application/order_service.py`、`application/payment_service.py` |
| 活动图（下单与支付主流程） | `OrderService.submit` 的单事务流程 |
| 通信图（指派与抢单并发） | `infrastructure/db.py` 的 CAS 更新 + `BEGIN IMMEDIATE` |
| 部署图 | 单进程 Python 服务 + SQLite（见 `UML/UML部署图.puml`） |
| 16 屏 UI 设计稿 | `presentation/pages_*.py` + `presentation/static/app.css` |
