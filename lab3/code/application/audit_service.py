"""M11 日志与审计：17 类操作日志的写入与查询。

三条硬约束：
1. 与业务同事务写入——业务成功而日志缺失视为失败（REQ-019）；
2. 只追加、只读，任何角色（含管理员）都没有删除入口（REQ-023）；
3. 可见范围按角色收敛：管理员全平台，商家本店，顾客与配送人员只看与自己相关的。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import (
    CUSTOMER_VISIBLE_LOGS,
    RIDER_VISIBLE_LOGS,
    LogType,
    Role,
)
from domain.errors import Forbidden
from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import to_db


class AuditService(BaseService):
    """操作日志服务。"""

    def record(self, conn: sqlite3.Connection, *, actor_id: int, actor_role: str,
               log_type: str, target_type: str = "order", target_no: str = "",
               before: dict[str, Any] | None = None,
               after: dict[str, Any] | None = None, ip: str = "") -> None:
        """写一条日志。调用方必须已在业务事务中，保证"业务与日志同生共死"。"""
        repo.insert(
            conn,
            "operation_logs",
            {
                "actor_id": actor_id,
                "actor_role": str(actor_role),
                "log_type": str(log_type),
                "target_type": target_type,
                "target_no": target_no,
                "before_json": json.dumps(before or {}, ensure_ascii=False),
                "after_json": json.dumps(after or {}, ensure_ascii=False),
                "ip": ip,
                "created_at": to_db(self.clock.now()),
            },
        )

    def record_denied(self, conn: sqlite3.Connection, account: Account, *,
                      action: str, target_no: str = "", ip: str = "") -> None:
        """越权尝试也要记一条日志（REQ-019 异常情况 1），然后由调用方抛 403。"""
        self.record(
            conn,
            actor_id=account.id,
            actor_role=account.role,
            log_type=LogType.PERMISSION_DENIED,
            target_type="action",
            target_no=target_no or action,
            after={"action": action, "result": "denied"},
            ip=ip,
        )

    def query(self, conn: sqlite3.Connection, account: Account,
              scope: repo.LogScope) -> tuple[list[sqlite3.Row], int]:
        """按角色可见范围查询日志。"""
        self._apply_visibility(account, scope)
        return repo.logs_query(conn, scope)

    @staticmethod
    def _apply_visibility(account: Account, scope: repo.LogScope) -> None:
        """把角色可见范围翻译成 SQL 条件，越权数据在数据库层就被过滤掉。"""
        if account.role == Role.ADMIN:
            return
        if account.role == Role.MERCHANT:
            scope.extra_sql = (
                "(actor_id = ? OR target_no IN (SELECT o.order_no FROM orders o"
                " JOIN shops s ON s.id = o.shop_id WHERE s.merchant_id = ?))"
            )
            scope.extra_params = (account.id, account.id)
            return
        if account.role == Role.CUSTOMER:
            allowed = tuple(str(item) for item in CUSTOMER_VISIBLE_LOGS)
            scope.log_types = tuple(t for t in scope.log_types if t in allowed) or allowed
            scope.extra_sql = (
                "(actor_id = ? OR target_no IN (SELECT order_no FROM orders"
                " WHERE customer_id = ?))"
            )
            scope.extra_params = (account.id, account.id)
            return
        allowed = tuple(str(item) for item in RIDER_VISIBLE_LOGS)
        scope.log_types = tuple(t for t in scope.log_types if t in allowed) or allowed
        scope.extra_sql = (
            "(actor_id = ? OR target_no IN (SELECT o.order_no FROM orders o"
            " JOIN deliveries d ON d.order_id = o.id WHERE d.rider_id = ?))"
        )
        scope.extra_params = (account.id, account.id)

    def forbid_delete(self, conn: sqlite3.Connection, account: Account,
                      log_id: int, ip: str = "") -> None:
        """拒绝删除日志并留痕（REQ-023 异常情况 1）。"""
        self.record(
            conn,
            actor_id=account.id,
            actor_role=account.role,
            log_type=LogType.PERMISSION_DENIED,
            target_type="log",
            target_no=str(log_id),
            after={"action": "delete_log", "result": "rejected"},
            ip=ip,
        )
        raise Forbidden("日志只读，保留期内不提供删除入口")
