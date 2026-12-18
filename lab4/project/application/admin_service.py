"""M12 平台管理：全平台总览、账号管理、店铺治理与订单作废。

REQ-002 的红线在这里：管理员能看全平台数据，但不能改金额、支付状态与
配送状态，对订单只能"作废 + 原因"。越界的尝试会被拒绝并留下一条越权日志。
"""

from __future__ import annotations

import sqlite3
from typing import Any, NoReturn

from application.base import BaseService
from domain.enums import LogType, OrderStatus, Role
from domain.errors import Forbidden, NotFound, ValidationError
from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import to_db


class AdminService(BaseService):
    """平台管理服务。"""

    def _require_admin(self, account: Account, conn: sqlite3.Connection,
                       action: str, target: str = "") -> None:
        """仅管理员可用；非管理员尝试会被记一条越权日志。"""
        if account.role == Role.ADMIN:
            return
        self.services.audit.record_denied(conn, account, action=action, target_no=target)
        raise Forbidden("只有平台管理员可以执行该操作")

    def overview(self, conn: sqlite3.Connection, account: Account) -> dict[str, Any]:
        """管理端总览：今日指标、异常告警、店铺与账号概况。"""
        self._require_admin(account, conn, "admin_overview")
        shops = repo.shops_all(conn)
        snapshot = self.services.stats.today_snapshot(conn, None)
        failed_refunds = repo.refunds_of_status(conn, "failed")
        today = to_db(self.clock.now())
        start = today[:10] + "T00:00:00+00:00"
        denied_today = repo.scalar(
            conn,
            "SELECT COUNT(*) FROM operation_logs WHERE log_type = 'permission_denied'"
            " AND created_at >= ?",
            (start,),
        )
        pending_accept = repo.scalar(
            conn, "SELECT COUNT(*) FROM orders WHERE status = 'pending_accept'", ()
        )
        return {
            "snapshot": snapshot,
            "shops": shops,
            "shop_total": len(shops),
            "account_total": int(repo.scalar(conn, "SELECT COUNT(*) FROM accounts", ())),
            "customer_total": len(repo.accounts_of_role(conn, Role.CUSTOMER)),
            "rider_total": len(repo.accounts_of_role(conn, Role.RIDER)),
            "merchant_total": len(repo.accounts_of_role(conn, Role.MERCHANT)),
            "pending_accept": int(pending_accept),
            "failed_refunds": failed_refunds,
            "failed_refund_total": len(failed_refunds),
            "denied_today": int(denied_today),
            "recent_orders": repo.many(
                conn,
                "SELECT o.*, s.name AS shop_name FROM orders o JOIN shops s ON s.id = o.shop_id"
                " ORDER BY o.id DESC LIMIT 8",
            ),
        }

    def accounts(self, conn: sqlite3.Connection, account: Account, keyword: str = "",
                 page: int = 1) -> dict[str, Any]:
        """账号列表（分页）。"""
        self._require_admin(account, conn, "list_accounts")
        limit = self.settings.page_size
        rows, total = repo.accounts_page(conn, keyword.strip(), limit, (page - 1) * limit)
        return {"accounts": rows, "total": total, "page": page,
                "pages": max(1, (total + limit - 1) // limit)}

    def disable_account(self, conn: sqlite3.Connection, account: Account, account_id: int,
                        ip: str = "") -> None:
        """停用账号（委托账号服务，统一走强制下线）。"""
        self._require_admin(account, conn, "disable_account", str(account_id))
        self.services.account.set_status(conn, account, account_id, "disabled", ip)

    def enable_account(self, conn: sqlite3.Connection, account: Account, account_id: int,
                       ip: str = "") -> None:
        """启用账号。"""
        self._require_admin(account, conn, "enable_account", str(account_id))
        self.services.account.set_status(conn, account, account_id, "active", ip)

    def shops(self, conn: sqlite3.Connection, account: Account) -> list[sqlite3.Row]:
        """全平台店铺。"""
        self._require_admin(account, conn, "list_shops")
        return repo.shops_all(conn)

    def review_shop(self, conn: sqlite3.Connection, account: Account, shop_id: int,
                    review_status: str, ip: str = "") -> None:
        """店铺审核／下架。"""
        self._require_admin(account, conn, "review_shop", str(shop_id))
        if review_status not in {"approved", "suspended"}:
            raise ValidationError("审核状态只能是 approved 或 suspended")
        row = repo.shop_by_id(conn, shop_id)
        if row is None:
            raise NotFound("店铺不存在")
        repo.update(conn, "shops", shop_id, {"review_status": review_status})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.ACCOUNT_DISABLE, target_type="shop", target_no=str(shop_id),
            before={"review_status": str(row["review_status"])},
            after={"review_status": review_status}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(row["merchant_id"]), "店铺状态变更",
            f"店铺「{row['name']}」已被平台"
            f"{'下架' if review_status == 'suspended' else '恢复正常'}。",
        )

    def void_order(self, conn: sqlite3.Connection, account: Account, order_no: str,
                   reason: str, ip: str = "") -> dict[str, Any]:
        """订单作废：只记录作废标记与原因，不改金额、不改状态。"""
        self._require_admin(account, conn, "void_order", order_no)
        if not reason.strip():
            raise ValidationError("作废订单必须填写原因")
        order = repo.order_by_no(conn, order_no)
        if order is None:
            raise NotFound("订单不存在")
        if order["status"] in (OrderStatus.PENDING_PAYMENT, OrderStatus.PENDING_ACCEPT,
                               OrderStatus.PREPARING):
            raise ValidationError("进行中的订单请通过取消流程处理，作废只用于事后审计")
        repo.update(conn, "orders", int(order["id"]),
                    {"voided": 1, "void_reason": reason.strip()[:100]})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.CANCEL,
            target_type="order", target_no=order_no,
            before={"voided": int(order["voided"])},
            after={"voided": 1, "reason": reason.strip()}, ip=ip,
        )
        return {"result": "voided", "order_no": order_no}

    def refuse_amount_edit(self, conn: sqlite3.Connection, account: Account,
                           order_no: str, ip: str = "") -> NoReturn:
        """管理员改金额的尝试：拒绝并记一条越权日志（REQ-002、REQ-019）。"""
        self.services.audit.record_denied(
            conn, account, action="admin_edit_amount", target_no=order_no, ip=ip
        )
        raise Forbidden("管理员不得修改订单金额，请使用「作废 + 原因」")

    def failed_refunds(self, conn: sqlite3.Connection, account: Account) -> list[sqlite3.Row]:
        """退款失败的人工处理队列。"""
        self._require_admin(account, conn, "list_failed_refunds")
        return repo.refunds_of_status(conn, "failed")
