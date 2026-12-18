"""SQLite 连接与事务模板。

两条与需求直接相关的约束在这里落地：
1. 写事务用 BEGIN IMMEDIATE，等价于"先拿到写锁再改"，是并发抢单与超时取消
   出现冲突时"先落库者为准"的基础（REQ-008、REQ-021）；
2. 每个请求一个连接，异常回滚，正常提交，保证下单事务的原子性（REQ-007、REQ-022）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


class Database:
    """数据库门面：负责建库、建表与会话管理。"""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    def init_schema(self) -> None:
        """建表并设置 WAL，只在启动或测试初始化时调用。"""
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        """建立连接：行工厂为 sqlite3.Row，外键打开，等锁 10 秒。"""
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def session(self, write: bool = True) -> Iterator[sqlite3.Connection]:
        """一个工作单元：写事务串行化，异常整体回滚。"""
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()

    def query_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """只读查询（独立连接，不复用请求事务）。"""
        with self.session(write=False) as conn:
            return list(conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        """只读单行查询。"""
        with self.session(write=False) as conn:
            return conn.execute(sql, params).fetchone()

    def drop_all(self) -> None:
        """清空所有业务表，供演示重置与测试使用。"""
        tables = [
            "idempotency", "notifications", "operation_logs", "order_ledger",
            "deliveries", "refunds", "payments", "order_items", "orders",
            "addresses", "cart_items", "specs", "dishes", "categories",
            "shops", "sessions", "accounts",
        ]
        with self.session() as conn:
            for table in tables:
                conn.execute(f"DELETE FROM {table}")


def update_cas(conn: sqlite3.Connection, sql: str, params: tuple) -> bool:
    """条件更新（CAS）：WHERE 里带原状态，返回是否真的改到了行。

    这就是"以数据库行锁为最终裁决"的等价写法：两人同时抢单，
    只有一条 UPDATE 的 rowcount 为 1，另一条拿到 0 后返回 409。
    """
    return conn.execute(sql, params).rowcount == 1
