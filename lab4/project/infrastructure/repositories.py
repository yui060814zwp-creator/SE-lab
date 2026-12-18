"""数据访问层：所有 SQL 集中在此，应用服务只调用本模块的函数。

这样做的原因：换 PostgreSQL 时只改这一个文件；同时避免 12 个服务各写一份
"查订单列表"，导致分页、可见范围与字段口径不一致。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

WHITELIST = frozenset(
    {
        "accounts", "sessions", "shops", "categories", "dishes", "specs",
        "cart_items", "addresses", "orders", "order_items", "payments",
        "refunds", "deliveries", "order_ledger", "operation_logs",
        "notifications", "idempotency",
    }
)


# --------------------------------------------------------------------------
# 通用读写
# --------------------------------------------------------------------------
def insert(conn: sqlite3.Connection, table: str, values: dict[str, Any]) -> int:
    """插入一行，返回主键。表名走白名单，列名来自调用方常量。"""
    if table not in WHITELIST:
        raise ValueError(f"表名不在白名单内：{table}")
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cursor = conn.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())
    )
    return int(cursor.lastrowid or 0)


def update(conn: sqlite3.Connection, table: str, row_id: int,
           values: dict[str, Any]) -> int:
    """按主键更新，返回影响行数。"""
    if table not in WHITELIST:
        raise ValueError(f"表名不在白名单内：{table}")
    assignments = ", ".join(f"{column} = ?" for column in values)
    params = (*values.values(), row_id)
    return conn.execute(
        f"UPDATE {table} SET {assignments} WHERE id = ?", params
    ).rowcount


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> sqlite3.Row | None:
    """单行查询。"""
    return conn.execute(sql, params).fetchone()


def many(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """多行查询。"""
    return list(conn.execute(sql, params).fetchall())


def scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> Any:
    """单值查询，无行时返回 0。"""
    row = conn.execute(sql, params).fetchone()
    if row is None:
        return 0
    return row[0] if row[0] is not None else 0


# --------------------------------------------------------------------------
# 账号与会话
# --------------------------------------------------------------------------
def account_by_phone(conn: sqlite3.Connection, phone: str) -> sqlite3.Row | None:
    """按手机号查账号（唯一）。"""
    return one(conn, "SELECT * FROM accounts WHERE phone = ?", (phone,))


def account_by_id(conn: sqlite3.Connection, account_id: int) -> sqlite3.Row | None:
    """按主键查账号。"""
    return one(conn, "SELECT * FROM accounts WHERE id = ?", (account_id,))


def accounts_of_role(conn: sqlite3.Connection, role: str) -> list[sqlite3.Row]:
    """按角色列账号。"""
    return many(conn, "SELECT * FROM accounts WHERE role = ? ORDER BY id", (role,))


def accounts_page(conn: sqlite3.Connection, keyword: str, limit: int,
                  offset: int) -> tuple[list[sqlite3.Row], int]:
    """账号管理列表：按手机号或姓名模糊匹配。"""
    like = f"%{keyword}%"
    rows = many(
        conn,
        f"SELECT * FROM accounts WHERE phone LIKE '{like}' OR name LIKE '{like}'"
        " ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    total = scalar(
        conn, f"SELECT COUNT(*) FROM accounts WHERE phone LIKE '{like}' OR name LIKE '{like}'"
    )
    return rows, int(total)


def session_by_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """按令牌取会话。"""
    return one(conn, "SELECT * FROM sessions WHERE token = ?", (token,))


def sessions_of_account(conn: sqlite3.Connection, account_id: int) -> list[sqlite3.Row]:
    """某账号的全部会话（强制下线用）。"""
    return many(conn, "SELECT * FROM sessions WHERE account_id = ?", (account_id,))


# --------------------------------------------------------------------------
# 店铺、菜品与规格
# --------------------------------------------------------------------------
def shop_by_id(conn: sqlite3.Connection, shop_id: int) -> sqlite3.Row | None:
    """按主键查店铺。"""
    return one(conn, "SELECT * FROM shops WHERE id = ?", (shop_id,))


def shops_of_merchant(conn: sqlite3.Connection, merchant_id: int) -> list[sqlite3.Row]:
    """商家的店铺列表（一家商家可有多家店，状态独立）。"""
    return many(conn, "SELECT * FROM shops WHERE merchant_id = ? ORDER BY id", (merchant_id,))


def shops_all(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """全平台店铺，管理员使用。"""
    return many(conn, "SELECT * FROM shops ORDER BY id")


def shop_by_merchant(conn: sqlite3.Connection, merchant_id: int,
                     shop_id: int) -> sqlite3.Row | None:
    """校验归属：只返回该商家自己的店铺。"""
    return one(
        conn, "SELECT * FROM shops WHERE id = ? AND merchant_id = ?", (shop_id, merchant_id)
    )


def categories_of_shop(conn: sqlite3.Connection, shop_id: int) -> list[sqlite3.Row]:
    """店铺分类。"""
    return many(
        conn, "SELECT * FROM categories WHERE shop_id = ? ORDER BY sort, id", (shop_id,)
    )


def dish_by_id(conn: sqlite3.Connection, dish_id: int) -> sqlite3.Row | None:
    """按主键查菜品。"""
    return one(conn, "SELECT * FROM dishes WHERE id = ?", (dish_id,))


def dishes_of_shop(conn: sqlite3.Connection, shop_id: int, listed_only: bool = False,
                   category_id: int | None = None, keyword: str = "",
                   price_min: int | None = None, price_max: int | None = None,
                   in_stock: bool = False, limit: int = 20,
                   offset: int = 0) -> list[sqlite3.Row]:
    """菜品查询：关键词、分类、价格区间、有货四项组合为"与"关系（REQ-005）。"""
    sql = [
        "SELECT d.*, c.name AS category_name,",
        "  (SELECT MIN(sp.price_cents) FROM specs sp WHERE sp.dish_id = d.id)",
        "    AS min_price_cents,",
        "  (SELECT COALESCE(SUM(sp.stock), 0) FROM specs sp WHERE sp.dish_id = d.id)",
        "    AS total_stock,",
        "  (SELECT COUNT(*) FROM specs sp WHERE sp.dish_id = d.id AND sp.sold_out = 0",
        "     AND sp.stock > 0) AS available_specs",
        "FROM dishes d JOIN categories c ON c.id = d.category_id",
        "WHERE d.shop_id = ?",
    ]
    params: list[Any] = [shop_id]
    if listed_only:
        sql.append("AND d.listed = 1")
    if category_id:
        sql.append("AND d.category_id = ?")
        params.append(category_id)
    if keyword:
        sql.append("AND (d.name LIKE ? OR d.intro LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    if price_min is not None:
        sql.append(
            "AND (SELECT MIN(sp.price_cents) FROM specs sp WHERE sp.dish_id = d.id) >= ?"
        )
        params.append(price_min)
    if price_max is not None:
        sql.append(
            "AND (SELECT MIN(sp.price_cents) FROM specs sp WHERE sp.dish_id = d.id) <= ?"
        )
        params.append(price_max)
    if in_stock:
        sql.append(
            "AND EXISTS (SELECT 1 FROM specs sp WHERE sp.dish_id = d.id"
            " AND sp.sold_out = 0 AND sp.stock > 0)"
        )
    sql.append("ORDER BY c.sort, d.id LIMIT ? OFFSET ?")
    params.extend([limit, offset])
    return many(conn, " ".join(sql), tuple(params))


def count_dishes(conn: sqlite3.Connection, shop_id: int) -> int:
    """店铺菜品种数（含未上架）。"""
    return int(scalar(conn, "SELECT COUNT(*) FROM dishes WHERE shop_id = ?", (shop_id,)))


def min_price_of_dish(conn: sqlite3.Connection, dish_id: int) -> int:
    """菜品展示价 = 可选规格最低价（REQ-004）。"""
    return int(scalar(conn, "SELECT COALESCE(MIN(price_cents), 0) FROM specs WHERE dish_id = ?",
                      (dish_id,)))


def specs_of_dish(conn: sqlite3.Connection, dish_id: int) -> list[sqlite3.Row]:
    """菜品的全部规格。"""
    return many(conn, "SELECT * FROM specs WHERE dish_id = ? ORDER BY price_cents", (dish_id,))


def spec_by_id(conn: sqlite3.Connection, spec_id: int) -> sqlite3.Row | None:
    """按主键查规格。"""
    return one(conn, "SELECT * FROM specs WHERE id = ?", (spec_id,))


def spec_duplicate(conn: sqlite3.Connection, dish_id: int, name: str,
                   exclude_id: int = 0) -> bool:
    """同店内规格名称是否重复（REQ-004 异常情况 2）。"""
    row = one(
        conn, "SELECT 1 FROM specs WHERE dish_id = ? AND name = ? AND id <> ?",
        (dish_id, name, exclude_id),
    )
    return row is not None


def dish_referenced(conn: sqlite3.Connection, dish_id: int) -> bool:
    """菜品是否被历史订单引用：被引用则只允许下架（REQ-004）。"""
    row = one(conn, "SELECT 1 FROM order_items WHERE dish_id = ? LIMIT 1", (dish_id,))
    return row is not None


def decrement_stock(conn: sqlite3.Connection, spec_id: int, qty: int) -> bool:
    """带条件的库存扣减：库存不足时返回 False，天然防超卖。"""
    return conn.execute(
        "UPDATE specs SET stock = stock - ? WHERE id = ? AND stock >= ? AND sold_out = 0",
        (qty, spec_id, qty),
    ).rowcount == 1


def restore_stock(conn: sqlite3.Connection, spec_id: int, qty: int) -> None:
    """释放库存（订单取消、超时关闭）。"""
    conn.execute("UPDATE specs SET stock = stock + ? WHERE id = ?", (qty, spec_id))


# --------------------------------------------------------------------------
# 购物车与地址
# --------------------------------------------------------------------------
def cart_of(conn: sqlite3.Connection, customer_id: int) -> list[sqlite3.Row]:
    """购物车行，带菜品与规格的当前价格、库存、上下架状态。"""
    return many(
        conn,
        "SELECT c.id, c.customer_id, c.shop_id, c.dish_id, c.spec_id, c.qty,"
        " c.price_cents_at_add, c.created_at, d.name AS dish_name, d.intro,"
        " d.listed, s.name AS spec_name, s.price_cents, s.stock, s.sold_out,"
        " s.price_cents * c.qty AS amount_cents"
        " FROM cart_items c JOIN dishes d ON d.id = c.dish_id"
        " JOIN specs s ON s.id = c.spec_id"
        " WHERE c.customer_id = ? ORDER BY c.id",
        (customer_id,),
    )


def cart_row(conn: sqlite3.Connection, customer_id: int,
             spec_id: int) -> sqlite3.Row | None:
    """购物车单行（用户 + 规格唯一）。"""
    return one(
        conn, "SELECT * FROM cart_items WHERE customer_id = ? AND spec_id = ?",
        (customer_id, spec_id),
    )


def cart_shop(conn: sqlite3.Connection, customer_id: int) -> sqlite3.Row | None:
    """购物车当前所属店铺（同店约束用）。"""
    return one(
        conn, "SELECT s.* FROM cart_items c JOIN shops s ON s.id = c.shop_id"
        " WHERE c.customer_id = ? LIMIT 1",
        (customer_id,),
    )


def addresses_of(conn: sqlite3.Connection, customer_id: int) -> list[sqlite3.Row]:
    """顾客地址列表，默认地址在前。"""
    return many(
        conn,
        "SELECT * FROM addresses WHERE customer_id = ? ORDER BY is_default DESC, id DESC",
        (customer_id,),
    )


def address_by_id(conn: sqlite3.Connection, address_id: int,
                  customer_id: int) -> sqlite3.Row | None:
    """按归属取地址，避免越权读到他人地址。"""
    return one(
        conn, "SELECT * FROM addresses WHERE id = ? AND customer_id = ?",
        (address_id, customer_id),
    )


def address_count(conn: sqlite3.Connection, customer_id: int) -> int:
    """地址数量（上限 10）。"""
    return int(scalar(conn, "SELECT COUNT(*) FROM addresses WHERE customer_id = ?",
                      (customer_id,)))


# --------------------------------------------------------------------------
# 订单
# --------------------------------------------------------------------------
@dataclass
class OrderScope:
    """订单查询范围与筛选条件，四类角色共用一套查询。"""

    customer_id: int | None = None
    shop_id: int | None = None
    rider_id: int | None = None
    statuses: tuple[str, ...] = ()
    date_from: str = ""
    date_to: str = ""
    amount_min: int | None = None
    amount_max: int | None = None
    order_no: str = ""
    phone_tail: str = ""
    limit: int = 20
    offset: int = 0
    exclude_voided: bool = False
    extra_sql: str = ""
    extra_params: tuple = field(default=())


def order_by_no(conn: sqlite3.Connection, order_no: str) -> sqlite3.Row | None:
    """按订单号查订单。"""
    return one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))


def order_by_id(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    """按主键查订单。"""
    return one(conn, "SELECT * FROM orders WHERE id = ?", (order_id,))


def order_with_shop(conn: sqlite3.Connection, order_no: str) -> sqlite3.Row | None:
    """订单 + 店铺名，详情页使用。"""
    return one(
        conn,
        "SELECT o.*, s.name AS shop_name, s.phone AS shop_phone, s.address AS shop_address"
        " FROM orders o JOIN shops s ON s.id = o.shop_id WHERE o.order_no = ?",
        (order_no,),
    )


def order_items(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    """订单明细（价格快照）。"""
    return many(conn, "SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,))


def ledger_of_order(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    """状态流水，按写入顺序。"""
    return many(
        conn, "SELECT * FROM order_ledger WHERE order_id = ? ORDER BY id", (order_id,)
    )


def transition_order(conn: sqlite3.Connection, order_id: int, from_status: str,
                     to_status: str, extra: dict[str, Any] | None = None) -> bool:
    """CAS 改写状态：WHERE 带原状态，返回是否成功（并发冲突时返回 False）。"""
    values: dict[str, Any] = {"status": to_status}
    if extra:
        values.update(extra)
    assignments = ", ".join(f"{column} = ?" for column in values)
    params = (*values.values(), order_id, from_status)
    return conn.execute(
        f"UPDATE orders SET {assignments} WHERE id = ? AND status = ?", params
    ).rowcount == 1


def orders_query(conn: sqlite3.Connection, scope: OrderScope) -> tuple[list[sqlite3.Row], int]:
    """按范围分页查询订单，返回（当前页, 总数）。"""
    where = ["1 = 1"]
    params: list[Any] = []
    if scope.customer_id is not None:
        where.append("o.customer_id = ?")
        params.append(scope.customer_id)
    if scope.shop_id is not None:
        where.append("o.shop_id = ?")
        params.append(scope.shop_id)
    if scope.rider_id is not None:
        where.append("EXISTS (SELECT 1 FROM deliveries dv WHERE dv.order_id = o.id"
                     " AND dv.rider_id = ?)")
        params.append(scope.rider_id)
    if scope.statuses:
        marks = ", ".join("?" for _ in scope.statuses)
        where.append(f"o.status IN ({marks})")
        params.extend(scope.statuses)
    if scope.date_from:
        where.append("o.created_at >= ?")
        params.append(scope.date_from)
    if scope.date_to:
        where.append("o.created_at < ?")
        params.append(scope.date_to)
    if scope.amount_min is not None:
        where.append("o.total_cents >= ?")
        params.append(scope.amount_min)
    if scope.amount_max is not None:
        where.append("o.total_cents <= ?")
        params.append(scope.amount_max)
    if scope.order_no:
        where.append("o.order_no LIKE ?")
        params.append(f"%{scope.order_no}%")
    if scope.phone_tail:
        where.append("substr(o.phone_snapshot, -4) = ?")
        params.append(scope.phone_tail)
    if scope.exclude_voided:
        where.append("o.voided = 0")
    if scope.extra_sql:
        where.append(scope.extra_sql)
        params.extend(scope.extra_params)
    condition = " AND ".join(where)
    total = int(scalar(conn, f"SELECT COUNT(*) FROM orders o WHERE {condition}", tuple(params)))
    rows = many(
        conn,
        "SELECT o.*, s.name AS shop_name,"
        " (SELECT COALESCE(SUM(i.qty), 0) FROM order_items i WHERE i.order_id = o.id)"
        " AS item_count,"
        " (SELECT d.rider_id FROM deliveries d WHERE d.order_id = o.id) AS rider_id"
        f" FROM orders o JOIN shops s ON s.id = o.shop_id WHERE {condition}"
        " ORDER BY o.created_at DESC, o.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (scope.limit, scope.offset),
    )
    return rows, total


# --------------------------------------------------------------------------
# 支付、退款、配送
# --------------------------------------------------------------------------
def payment_by_order(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    """订单的支付单。"""
    return one(conn, "SELECT * FROM payments WHERE order_id = ? ORDER BY id DESC",
               (order_id,))


def payment_by_txn(conn: sqlite3.Connection, channel: str,
                   txn_no: str) -> sqlite3.Row | None:
    """按渠道交易号查支付单，用于回调幂等。"""
    return one(conn, "SELECT * FROM payments WHERE channel = ? AND channel_txn_no = ?",
               (channel, txn_no))


def refund_by_order(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    """订单的退款单（唯一索引保证只有一条）。"""
    return one(conn, "SELECT * FROM refunds WHERE order_id = ?", (order_id,))


def refunds_of_status(conn: sqlite3.Connection, status: str) -> list[sqlite3.Row]:
    """按状态列退款单，人工队列用。"""
    return many(conn, "SELECT * FROM refunds WHERE status = ? ORDER BY id", (status,))


def delivery_by_order(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    """订单的配送单。"""
    return one(conn, "SELECT * FROM deliveries WHERE order_id = ?", (order_id,))


def delivery_by_no(conn: sqlite3.Connection, delivery_no: str) -> sqlite3.Row | None:
    """按配送单号查。"""
    return one(conn, "SELECT * FROM deliveries WHERE delivery_no = ?", (delivery_no,))


def delivery_pool(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    """抢单池：待接单配送单，带订单与店铺信息。

    订单可能停在"配送中"：商家撤回指派只会把配送单退回待接单，订单不回退——
    状态机没有"配送中 → 待配送"这条回边，重新指派因此不再触发订单转换。
    """
    return many(
        conn,
        "SELECT dv.*, o.order_no, o.total_cents, o.address_snapshot, o.status AS order_status,"
        " s.name AS shop_name, s.address AS shop_address"
        " FROM deliveries dv JOIN orders o ON o.id = dv.order_id"
        " JOIN shops s ON s.id = o.shop_id"
        " WHERE dv.status = 'waiting' AND o.status IN ('pending_delivery', 'delivering')"
        " ORDER BY dv.created_at LIMIT ?",
        (limit,),
    )


def deliveries_of_rider(conn: sqlite3.Connection, rider_id: int) -> list[sqlite3.Row]:
    """配送人员的任务：进行中在前。"""
    return many(
        conn,
        "SELECT dv.*, o.order_no, o.status AS order_status, o.address_snapshot,"
        " o.contact_snapshot, o.phone_snapshot, o.total_cents, s.name AS shop_name,"
        " s.address AS shop_address, s.lat AS shop_lat, s.lng AS shop_lng"
        " FROM deliveries dv JOIN orders o ON o.id = dv.order_id"
        " JOIN shops s ON s.id = o.shop_id"
        " WHERE dv.rider_id = ? ORDER BY CASE dv.status WHEN 'picked' THEN 0"
        " WHEN 'assigned' THEN 1 ELSE 2 END, dv.id DESC",
        (rider_id,),
    )


def update_delivery_cas(conn: sqlite3.Connection, delivery_id: int, from_status: str,
                        to_status: str, extra: dict[str, Any] | None = None) -> bool:
    """配送单的状态 CAS，抢单并发时只有一条成功。"""
    values: dict[str, Any] = {"status": to_status}
    if extra:
        values.update(extra)
    assignments = ", ".join(f"{column} = ?" for column in values)
    params = (*values.values(), delivery_id, from_status)
    return conn.execute(
        f"UPDATE deliveries SET {assignments} WHERE id = ? AND status = ?", params
    ).rowcount == 1


def transition_order_by_delivery(conn: sqlite3.Connection, order_id: int,
                                 from_status: str, to_status: str) -> bool:
    """配送动作联动订单状态，同样走 CAS。"""
    return transition_order(conn, order_id, from_status, to_status)


# --------------------------------------------------------------------------
# 日志、通知
# --------------------------------------------------------------------------
@dataclass
class LogScope:
    """操作日志查询条件（时间、操作人、操作类型、对象编号）。"""

    actor_id: int | None = None
    log_types: tuple[str, ...] = ()
    target_no: str = ""
    date_from: str = ""
    date_to: str = ""
    limit: int = 50
    offset: int = 0
    extra_sql: str = ""
    extra_params: tuple = field(default=())


def logs_query(conn: sqlite3.Connection, scope: LogScope) -> tuple[list[sqlite3.Row], int]:
    """日志分页查询，按写入顺序倒序。"""
    where = ["1 = 1"]
    params: list[Any] = []
    if scope.actor_id is not None:
        where.append("actor_id = ?")
        params.append(scope.actor_id)
    if scope.log_types:
        marks = ", ".join("?" for _ in scope.log_types)
        where.append(f"log_type IN ({marks})")
        params.extend(scope.log_types)
    if scope.target_no:
        where.append("target_no = ?")
        params.append(scope.target_no)
    if scope.date_from:
        where.append("created_at >= ?")
        params.append(scope.date_from)
    if scope.date_to:
        where.append("created_at < ?")
        params.append(scope.date_to)
    if scope.extra_sql:
        where.append(scope.extra_sql)
        params.extend(scope.extra_params)
    condition = " AND ".join(where)
    total = int(scalar(conn, f"SELECT COUNT(*) FROM operation_logs WHERE {condition}",
                       tuple(params)))
    rows = many(
        conn,
        f"SELECT * FROM operation_logs WHERE {condition}"
        " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (scope.limit, scope.offset),
    )
    return rows, total


def notifications_of(conn: sqlite3.Connection, user_id: int,
                     limit: int = 20) -> list[sqlite3.Row]:
    """站内通知，最新在前。"""
    return many(
        conn,
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )


def notification_count(conn: sqlite3.Connection, user_id: int) -> int:
    """未读通知数。"""
    return int(scalar(conn, "SELECT COUNT(*) FROM notifications WHERE user_id = ?"
                            " AND read_at IS NULL", (user_id,)))


# --------------------------------------------------------------------------
# 统计（REQ-015）：口径集中在此，避免界面各算一套
# --------------------------------------------------------------------------
PAID_STATUSES = (
    "pending_accept", "preparing", "pending_delivery", "delivering",
    "completed", "cancelled", "refunded",
)


def stats_revenue(conn: sqlite3.Connection, shop_id: int | None, start: str,
                  end: str) -> tuple[int, int]:
    """返回（支付成功金额, 退款金额）。退款按退款发生时间计入。"""
    shop_clause = " AND o.shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    marks = ", ".join("?" for _ in PAID_STATUSES)
    paid = int(scalar(
        conn,
        "SELECT COALESCE(SUM(o.total_cents), 0) FROM orders o"
        f" WHERE o.paid_at IS NOT NULL AND o.status IN ({marks})"
        " AND o.paid_at >= ? AND o.paid_at < ?" + shop_clause,
        tuple(PAID_STATUSES) + tuple(params),
    ))
    refund_params: list[Any] = [start, end]
    refund_clause = ""
    if shop_id:
        refund_clause = " AND o.shop_id = ?"
        refund_params.append(shop_id)
    refunded = int(scalar(
        conn,
        "SELECT COALESCE(SUM(r.amount_cents), 0) FROM refunds r"
        " JOIN orders o ON o.id = r.order_id"
        " WHERE r.status = 'refunded' AND r.done_at >= ? AND r.done_at < ?" + refund_clause,
        tuple(refund_params),
    ))
    return paid, refunded


def stats_order_count(conn: sqlite3.Connection, shop_id: int | None, start: str,
                      end: str) -> dict[str, int]:
    """订单量、取消量、完成量；订单量不含已关闭的未支付单。"""
    shop_clause = " AND shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    rows = many(
        conn,
        "SELECT status, COUNT(*) AS cnt FROM orders WHERE created_at >= ? AND created_at < ?"
        + shop_clause + " GROUP BY status",
        tuple(params),
    )
    result = {str(row["status"]): int(row["cnt"]) for row in rows}
    total = sum(cnt for status, cnt in result.items() if status != "closed")
    result["total"] = total
    return result


def stats_sales_rank(conn: sqlite3.Connection, shop_id: int | None, start: str,
                     end: str, limit: int = 5) -> list[sqlite3.Row]:
    """销量排行：按明细快照的名称聚合，已完成与配送中的订单计入。"""
    shop_clause = " AND o.shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    return many(
        conn,
        "SELECT i.dish_name, SUM(i.qty) AS qty, SUM(i.amount_cents) AS amount"
        " FROM order_items i JOIN orders o ON o.id = i.order_id"
        " WHERE o.created_at >= ? AND o.created_at < ?"
        " AND o.status IN ('completed', 'delivering', 'pending_delivery')"
        + shop_clause +
        " GROUP BY i.dish_name ORDER BY qty DESC LIMIT ?",
        tuple(params) + (limit,),
    )


def stats_avg_accept_seconds(conn: sqlite3.Connection, shop_id: int | None, start: str,
                             end: str) -> float:
    """平均接单时长 = 接单时间 − 支付时间。"""
    shop_clause = " AND shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    value = scalar(
        conn,
        "SELECT AVG((julianday(accepted_at) - julianday(paid_at)) * 86400)"
        " FROM orders WHERE paid_at IS NOT NULL AND accepted_at IS NOT NULL"
        " AND created_at >= ? AND created_at < ?" + shop_clause,
        tuple(params),
    )
    return float(value)


def stats_avg_delivery_seconds(conn: sqlite3.Connection, shop_id: int | None, start: str,
                               end: str) -> float:
    """平均配送时长 = 送达时间 − 配送人员接单时间。"""
    shop_clause = " AND o.shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    value = scalar(
        conn,
        "SELECT AVG((julianday(dv.delivered_at) - julianday(dv.assigned_at)) * 86400)"
        " FROM deliveries dv JOIN orders o ON o.id = dv.order_id"
        " WHERE dv.delivered_at IS NOT NULL AND dv.assigned_at IS NOT NULL"
        " AND o.created_at >= ? AND o.created_at < ?" + shop_clause,
        tuple(params),
    )
    return float(value)


def stats_daily_amount(conn: sqlite3.Connection, shop_id: int | None, start: str,
                       end: str) -> list[sqlite3.Row]:
    """按日汇总成交额，用于柱状图。"""
    shop_clause = " AND shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    return many(
        conn,
        "SELECT substr(paid_at, 1, 10) AS day, SUM(total_cents) AS amount"
        " FROM orders WHERE paid_at IS NOT NULL AND paid_at >= ? AND paid_at < ?"
        + shop_clause + " GROUP BY day ORDER BY day",
        tuple(params),
    )


def stats_fail_reasons(conn: sqlite3.Connection, shop_id: int | None, start: str,
                       end: str) -> list[sqlite3.Row]:
    """配送失败原因分布（REQ-010 异常情况 4）。"""
    shop_clause = " AND o.shop_id = ?" if shop_id else ""
    params: list[Any] = [start, end]
    if shop_id:
        params.append(shop_id)
    return many(
        conn,
        "SELECT dv.fail_reason, COUNT(*) AS cnt FROM deliveries dv"
        " JOIN orders o ON o.id = dv.order_id"
        " WHERE dv.fail_reason IS NOT NULL AND o.created_at >= ? AND o.created_at < ?"
        + shop_clause + " GROUP BY dv.fail_reason ORDER BY cnt DESC",
        tuple(params),
    )
