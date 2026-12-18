"""幂等键：Redis + 唯一索引的本地等价实现（REQ-007）。

两张用途：
1. 下单：同一顾客同一键 30 分钟内重复提交只生成一单，键内容变化时仍返回首次结果；
2. 支付回调与退款回执：靠渠道交易号唯一索引兜底，重复处理不重复改状态。

本地实现用 idempotency 表的复合主键代替 Redis 判重，用唯一索引兜底，
与设计文档中的"Redis 前置过滤 + 数据库唯一索引裁决"结构一致。
"""

from __future__ import annotations

import base64
import pickle
import sqlite3
from datetime import datetime, timedelta

from domain.errors import Conflict

STATE_RUNNING = "running"
STATE_DONE = "done"


class IdempotencyStore:
    """幂等键存取。"""

    def __init__(self, ttl_seconds: int) -> None:
        self.ttl_seconds = ttl_seconds

    def reserve(self, conn: sqlite3.Connection, key: str, scope: str,
                now: datetime) -> dict | None:
        """占位；已完成的键直接返回首次结果，处理中的键返回 409。"""
        row = conn.execute(
            "SELECT state, payload, created_at FROM idempotency WHERE key = ? AND scope = ?",
            (key, scope),
        ).fetchone()
        if row is not None:
            created = datetime.fromisoformat(row["created_at"])
            if now - created <= timedelta(seconds=self.ttl_seconds):
                if row["state"] == STATE_DONE:
                    raw = row["payload"]
                    return pickle.loads(base64.b64decode(raw)) if raw else {}
                raise Conflict("同一请求正在处理中，请勿重复提交")
        conn.execute(
            "INSERT OR REPLACE INTO idempotency (key, scope, state, payload, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, scope, STATE_RUNNING, "", now.isoformat(timespec="seconds")),
        )
        return None

    def complete(self, conn: sqlite3.Connection, key: str, scope: str,
                 payload: dict, now: datetime) -> None:
        """写入首次结果。"""
        conn.execute(
            "INSERT OR REPLACE INTO idempotency (key, scope, state, payload, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, scope, STATE_DONE,
             base64.b64encode(pickle.dumps(payload)).decode("ascii"),
             now.isoformat(timespec="seconds")),
        )

    def purge(self, conn: sqlite3.Connection, now: datetime) -> int:
        """清理过期键，返回删除条数。"""
        cutoff = (now - timedelta(seconds=self.ttl_seconds)).isoformat(timespec="seconds")
        return conn.execute("DELETE FROM idempotency WHERE created_at < ?", (cutoff,)).rowcount
