"""M10 通知与提醒：站内消息。

支付成功、催接单、超时取消、退款结果、配送超时都通过这里推送。
设计上通知是"尽力而为"：写消息失败不应阻断状态流转，因此调用方
统一用 try/except 包住（见各服务中的 _notify）。
"""

from __future__ import annotations

import sqlite3

from application.base import BaseService
from infrastructure import repositories as repo
from infrastructure.clock import to_db


class NotifyService(BaseService):
    """站内通知服务。"""

    def push(self, conn: sqlite3.Connection, user_id: int, title: str, body: str,
             order_no: str = "") -> int:
        """写一条站内消息，返回消息 id。"""
        return repo.insert(
            conn,
            "notifications",
            {
                "user_id": user_id,
                "order_no": order_no,
                "title": title,
                "body": body,
                "created_at": to_db(self.clock.now()),
            },
        )

    def inbox(self, conn: sqlite3.Connection, user_id: int,
              limit: int = 20) -> list[sqlite3.Row]:
        """收件箱，最新在前。"""
        return repo.notifications_of(conn, user_id, limit)

    def unread_count(self, conn: sqlite3.Connection, user_id: int) -> int:
        """未读条数。"""
        return repo.notification_count(conn, user_id)

    def mark_read(self, conn: sqlite3.Connection, user_id: int) -> int:
        """全部标记已读。"""
        return conn.execute(
            "UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
            (to_db(self.clock.now()), user_id),
        ).rowcount

    def safe_push(self, conn: sqlite3.Connection, user_id: int | None, title: str,
                  body: str, order_no: str = "") -> None:
        """给可能为空的对象推送；任何失败都吞掉，不阻断主流程。"""
        if not user_id:
            return
        try:
            self.push(conn, user_id, title, body, order_no)
        except sqlite3.Error:  # pragma: no cover - 通知失败不影响业务
            pass
