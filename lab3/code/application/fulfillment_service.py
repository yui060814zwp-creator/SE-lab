"""M6 商家履约：接单、拒单、出餐，以及 3 分钟提醒与 5 分钟自动取消。

出餐时要同时生成唯一配送单（REQ-009），两者在同一事务里完成：
配送单建不出来，订单就不应该进入"待配送"。
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import DeliveryStatus, DeliveryType, LogType, OrderEvent, OrderStatus, Role
from domain.errors import Conflict, NotFound, ValidationError
from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import parse_db, to_db
from infrastructure.security import new_order_no


class FulfillmentService(BaseService):
    """商家履约服务。"""

    def accept(self, conn: sqlite3.Connection, account: Account, order_no: str,
               ip: str = "") -> sqlite3.Row:
        """接单：待接单 → 制作中，记录接单时间。"""
        order = self.services.order.load_for_actor(conn, account, order_no)
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以接单")
        new = self.services.order.apply_event(
            conn, order, OrderEvent.MERCHANT_ACCEPT, actor_id=account.id,
            actor_role=account.role, extra={"accepted_at": to_db(self.clock.now())},
        )
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.ACCEPT,
            target_type="order", target_no=order_no,
            before={"status": str(order["status"])}, after={"status": str(new["status"])},
            ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "商家已接单",
            f"订单 {order_no} 已接单，正在制作。", order_no,
        )
        return new

    def reject(self, conn: sqlite3.Connection, account: Account, order_no: str,
               reason: str, ip: str = "") -> dict[str, Any]:
        """拒单必须选原因，拒单后自动全额退款（委托订单服务统一处理）。"""
        return self.services.order.reject(conn, account, order_no, reason, ip)

    def serve(self, conn: sqlite3.Connection, account: Account, order_no: str,
              ip: str = "") -> dict[str, Any]:
        """出餐：制作中 → 待配送，并在同一事务内生成配送单。"""
        order = self.services.order.load_for_actor(conn, account, order_no)
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以操作出餐")
        now = to_db(self.clock.now())
        new = self.services.order.apply_event(
            conn, order, OrderEvent.MERCHANT_SERVE, actor_id=account.id,
            actor_role=account.role, extra={"served_at": now},
        )
        delivery_no, delivery_status = self._create_delivery(conn, new, now)
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.SERVE,
            target_type="order", target_no=order_no,
            before={"status": str(order["status"])},
            after={"status": str(new["status"]), "delivery_no": delivery_no}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "商家已出餐",
            f"订单 {order_no} 已出餐，"
            + ("请到店取餐。" if new["delivery_type"] == DeliveryType.PICKUP
               else "等待配送人员接单。"),
            order_no,
        )
        return {"order": new, "delivery_no": delivery_no,
                "delivery_status": delivery_status}

    def _create_delivery(self, conn: sqlite3.Connection, order: sqlite3.Row,
                         now: str) -> tuple[str, str]:
        """生成唯一配送单；自取单直接置为已作废，不进抢单池。"""
        if repo.delivery_by_order(conn, int(order["id"])) is not None:
            existing = repo.delivery_by_order(conn, int(order["id"]))
            return str(existing["delivery_no"]), str(existing["status"])
        delivery_no = new_order_no("DL")
        pick_code = f"{secrets.randbelow(10_000):04d}"
        status = (DeliveryStatus.VOID if order["delivery_type"] == DeliveryType.PICKUP
                  else DeliveryStatus.WAITING)
        repo.insert(
            conn, "deliveries",
            {
                "order_id": int(order["id"]),
                "delivery_no": delivery_no,
                "rider_id": None,
                "status": str(status),
                "pick_code": pick_code,
                "created_at": now,
                "void_reason": "到店自取，无需配送" if status == DeliveryStatus.VOID else None,
            },
        )
        return delivery_no, str(status)

    def pickup_done(self, conn: sqlite3.Connection, account: Account, order_no: str,
                    ip: str = "") -> dict[str, Any]:
        """自取订单的"顾客已取餐"：待配送 → 配送中 → 已完成。"""
        order = self.services.order.load_for_actor(conn, account, order_no)
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以确认取餐")
        if order["delivery_type"] != DeliveryType.PICKUP:
            raise ValidationError("该订单为配送订单，请由配送人员操作送达")
        if order["status"] != OrderStatus.PENDING_DELIVERY:
            raise Conflict("订单当前状态不能确认取餐")
        now = to_db(self.clock.now())
        mid = self.services.order.apply_event(
            conn, order, OrderEvent.DELIVERY_ASSIGNED, actor_id=account.id,
            actor_role=account.role, extra={},
        )
        done = self.services.order.apply_event(
            conn, mid, OrderEvent.RIDER_DELIVERED, actor_id=0, actor_role=Role.SYSTEM,
            extra={"delivered_at": now},
        )
        delivery = repo.delivery_by_order(conn, int(order["id"]))
        if delivery is not None:
            repo.update(conn, "deliveries", int(delivery["id"]),
                        {"status": str(DeliveryStatus.DELIVERED), "delivered_at": now})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.DELIVER,
            target_type="order", target_no=order_no,
            after={"mode": "pickup", "status": str(done["status"])}, ip=ip,
        )
        return {"order": done}

    def scan_timeouts(self, conn: sqlite3.Connection) -> dict[str, int]:
        """3 分钟提醒、5 分钟自动取消（REQ-008）。"""
        now = self.clock.now()
        rows = repo.many(
            conn,
            "SELECT * FROM orders WHERE status = 'pending_accept' AND paid_at IS NOT NULL"
            " ORDER BY id",
        )
        reminded = 0
        cancelled = 0
        for row in rows:
            paid = parse_db(row["paid_at"])
            if paid is None:
                continue
            elapsed = (now - paid).total_seconds()
            if elapsed >= self.settings.accept_timeout_seconds:
                if self._auto_cancel(conn, row):
                    cancelled += 1
            elif elapsed >= self.settings.accept_remind_seconds and not row["accept_reminded_at"]:
                self._remind(conn, row)
                reminded += 1
        return {"reminded": reminded, "cancelled": cancelled}

    def _remind(self, conn: sqlite3.Connection, order: sqlite3.Row) -> None:
        """3 分钟提醒商家，并记下提醒时间避免重复。"""
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        repo.update(conn, "orders", int(order["id"]),
                    {"accept_reminded_at": to_db(self.clock.now())})
        self.services.notify.safe_push(
            conn, int(shop["merchant_id"]), "订单即将超时",
            f"订单 {order['order_no']} 已支付 3 分钟仍未接单，"
            f"{self.settings.accept_timeout_seconds // 60} 分钟未接单将自动取消并退款。",
            str(order["order_no"]),
        )

    def _auto_cancel(self, conn: sqlite3.Connection, order: sqlite3.Row) -> bool:
        """5 分钟未接单：系统取消并全额退款；与商家接单并发时以先落库者为准。"""
        try:
            new = self.services.order.apply_event(
                conn, order, OrderEvent.ACCEPT_TIMEOUT, actor_id=0,
                actor_role=Role.SYSTEM,
                extra={"cancelled_at": to_db(self.clock.now()),
                       "cancel_reason": "超时 5 分钟未接单，系统自动取消",
                       "cancel_by": Role.SYSTEM},
            )
        except Conflict:
            return False
        self.services.order.release_stock(conn, int(order["id"]))
        self.services.audit.record(
            conn, actor_id=0, actor_role=Role.SYSTEM, log_type=LogType.CANCEL,
            target_type="order", target_no=str(order["order_no"]),
            before={"status": str(order["status"])},
            after={"status": str(new["status"]), "reason": "超时未接单"},
        )
        self.services.order.start_refund(
            conn, new, reason="超时未接单自动取消", actor_role=Role.SYSTEM,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "订单已自动取消",
            f"订单 {order['order_no']} 因商家超时未接单已取消，退款处理中。",
            str(order["order_no"]),
        )
        return True

    def order_or_404(self, conn: sqlite3.Connection, order_no: str) -> sqlite3.Row:
        """履约相关操作的公共查询。"""
        order = repo.order_by_no(conn, order_no)
        if order is None:
            raise NotFound("订单不存在")
        return order
