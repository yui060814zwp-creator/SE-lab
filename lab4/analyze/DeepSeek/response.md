# DeepSeek 分析结果（2026-12-18，基于植入缺陷提交 2f0ed79）

模型共报告 **19 条候选**：其中 **16 条经复核为真实缺陷**（5 条为实验植入缺陷，
11 条为评审/模糊测试阶段确认的真实缺陷），**3 条为误报**。下面按“确认缺陷”与
“误报复核”列出；`P*` 为植入缺陷，`R*` 为真实缺陷。

## 一、确认缺陷

| 编号 | CWE / 类型 | 位置 | 关键代码 / 触发条件 | 影响与修复方向 |
| --- | --- | --- | --- | --- |
| P1 | CWE-404 资源泄漏 | `presentation/server.py:258` | `handle = open(target, "rb")`；随后只 `read()` 不关闭 | 句柄靠 GC 回收；并发或异常路径可能耗尽。改为 `Path.read_bytes()` |
| P2 | CWE-89 SQL 注入 | `infrastructure/repositories.py:92,97` | `f"... LIKE '{like}' ..."`，`keyword` 来自管理员搜索 | 单引号即可破坏语法或注入。改回 `?` 参数绑定 |
| P3 | CWE-476 空指针（None 解引用） | `application/catalog_service.py:44` | `dish = repo.dish_by_id(...)` 后直接 `dish["shop_id"]` | 不存在的菜品触发 `TypeError`→500。恢复 `if dish is None: raise NotFound` |
| P4 | CWE-798 硬编码密钥 | `config.py:14,37` | `PAY_SECRET = "sandbox-secret-2026"` 并覆盖环境变量 | 密钥不可轮换、随源码泄露。恢复 `os.environ.get(...)` |
| P5 | CWE-502 不安全反序列化 | `infrastructure/idempotency.py:14,42,58` | 数据库 payload 直接 `pickle.loads(base64.b64decode(...))` | 任意对象反序列化可 RCE。恢复 `json.loads/dumps` |
| R1 | CWE-22 路径穿越 | `presentation/server.py:249` | `/static/..%5cserver.py` 在 Windows 上把 `..\` 当子路径 | 可读取 `presentation/server.py` 等源码。仅允许单段文件名并 `resolve()+relative_to()` |
| R2 | CWE-20 非有限数值 | `domain/money.py:27` | `Decimal("INF").quantize(...)` 抛未捕获 `InvalidOperation` | 菜品价格接口 500。先 `is_finite()` 并捕获 `quantize` 的 `InvalidOperation` |
| R3 | CWE-20 非有限数值 | `presentation/server.py:1124` | `_to_cents("INF")` 中 `round(float("INF")*100)` 抛 `OverflowError` | 店铺筛选 500。改用 `math.isfinite()` 后返回 None |
| R4 | CWE-20 输入校验 | `presentation/server.py:214` | `/api/menu?shop_id=abc`、`/orders?page=abc` 等 `int()` 抛 `ValueError` 进入 500 兜底 | 应返回 422；`dispatch` 捕获 `(ValueError, OverflowError)` 转 422 |
| R5 | CWE-409 数据完整性 | `application/catalog_service.py:195` | 菜品无历史订单但仍在购物车时，先删 `specs` 触发外键错误 | 先删除引用该菜的 `cart_items`，再删规格与菜品 |
| R6 | CWE-20 越界数据 | `application/catalog_service.py:157` | `update_dish` 直接写入任意 `category_id` | 可把菜挂到别店分类。校验分类属于该菜所在店铺 |
| R7 | CWE-670 状态机死胡同 | `application/order_service.py:341,637` | `request_cancel` 接受 `delivering`，但状态机没有配送中“商家同意”的转换 | 申请无法处理。仅允许 `preparing/pending_delivery`，界面动作同步移除 |
| R8 | CWE-345 归属校验不足 | `application/payment_service.py:80` | 按交易号查到支付单后未校验 `payment.order_id == order.id` | 合法签名可把别单标记已支付。增加归属校验 |
| R9 | CWE-682 时间计算错误 | `application/shop_service.py:109` | `self.clock.now().astimezone().time()` 使用宿主机时区 | 部署在 UTC 主机时营业时间判断偏移 8 小时。改用 `astimezone(TZ_CN)` |
| R10 | CWE-20 请求解析 | `presentation/server.py:1167` | `int(Content-Length)`、`decode("utf-8")` 在 dispatch 之外，异常直接断连接 | 返回 400/413，限制 1 MiB 请求体 |
| R11 | CWE-670 流程不同步 | `application/order_service.py:655` | `switch_to_pickup` 后配送单变 `void`，`available_actions` 不再给骑手“送达” | 订单详情缺少收尾动作。对 `void` 且原因为“改为自取”补 `deliver` |

## 二、误报复核（模型自己标注为“待验证”，复核后驳回）

| 编号 | 位置 | 模型疑点 | 复核结论 |
| --- | --- | --- | --- |
| F1 | `application/order_service.py:514` | 管理员绕过归属校验可能越权读订单 | 需求 REQ-002 明确管理员可查看全平台数据；写操作另由服务拦截，非缺陷 |
| F2 | `application/payment_service.py:112` | 直接写 `"pay_success"` 字符串可能拼错 | 与 `OrderEvent.PAY_SUCCESS` 值一致，状态机按字符串查找，已验证 |
| F3 | `config.py:57` | `extras: dict` 疑似可变默认参数共享 | 实际使用 `field(default_factory=dict)`，安全 |

## 三、模型过程说明

- 模型先抽取 `domain/order_machine.py` 的 15 条转换并核对 `request_cancel` 的调用链，
  因此能发现 R7；这一点是静态规则工具最难覆盖的“需求—状态机—界面”一致性问题。
- 模型对 `sqlite3.Row` 的字段访问保持保守：只有给出不存在 ID 的调用链才判为
  P3，不对所有下标访问泛化报警，因此误报较低。
- 模型不能替代运行验证：P1 的资源泄漏、R2/R3 的非有限数值都是靠 Pylint/Hypothesis
  实际运行确认的；模型输出被逐条复核后才进入修复清单。
