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
python -m pytest -q                 # 单元测试 + 集成测试 + 模糊回归
python -m coverage run --source=domain,application -m pytest -q
python -m coverage report -m        # 目前总计 86%，订单状态机 96%
python -m pylint --rcfile=.pylintrc config.py run.py domain application infrastructure presentation tests
python -m bandit -r config.py run.py domain application infrastructure presentation
```

开发工具见 `requirements-dev.txt`，运行时仍然只依赖 Python 标准库。

## 实验四：分析与测试归档

实验四在不改变业务需求的前提下，对代码做了三类审查：Pylint / Bandit 静态分析、
DeepSeek 大语言模型审查、ESBMC 8.9 对 `domain.money.parse_qty` 的形式化验证；
测试侧增加 21 个回归/集成/模糊测试，CI 由仓库根目录 `.github/workflows/ci.yml`
在每次推送到 `main` 时自动执行；交付包内的 `project/.github/workflows/ci.yml`
是同一任务的独立运行版（把 `project/` 当作仓库根目录时使用）。

本轮修复的缺陷（均附带回归测试）：

| 编号 | 位置 | 问题 | 修复 |
| --- | --- | --- | --- |
| D1 | `presentation/server.py::_static` | Windows 下 `..\\` 可越出静态目录 | 仅允许单段文件名并用 `resolve()+relative_to()` 校验 |
| D2 | `domain/money.py::to_cents` | `INF`/`NaN` 泄漏 `decimal.InvalidOperation` | 拒绝非有限值并容错 `quantize` |
| D3 | `presentation/server.py::_to_cents` | `INF` 触发 `OverflowError` 导致 500 | 改用 `math.isfinite()` 判定 |
| D4 | `presentation/server.py::App.dispatch` | 查询串整数非法时 500 | 统一捕获解析异常返回 422 |
| D5 | `application/catalog_service.py` | 删除在购物车中的菜品时外键冲突 | 先清理 `cart_items` 引用 |
| D6 | `application/catalog_service.py` | 菜品可被改到别店分类 | 校验分类归属当前店铺 |
| D7 | `application/catalog_service.py::_dish_of_merchant` | 菜品不存在时 `None` 下标 | 恢复 404 判断 |
| D8 | `application/order_service.py::request_cancel` | 配送中申请取消进入无人处理的死胡同 | 仅允许制作中/待配送，界面动作同步 |
| D9 | `application/payment_service.py::callback` | 回调未校验支付单与订单归属 | 校验 `payment.order_id == order.id` |
| D10 | `application/shop_service.py::can_order` | 营业时间按宿主机时区判断 | 统一转为北京时间 `TZ_CN` |
| D11 | `presentation/server.py::Handler._handle` | 非法 Content-Length / UTF-8 导致连接异常 | 返回 400/413，并限制 1 MiB 请求体 |

植入的 5 个缺陷（仅用于工具能力评测，已在最终版本修复）与完整记录见
`../analyze/` 和 `../test/`。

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
