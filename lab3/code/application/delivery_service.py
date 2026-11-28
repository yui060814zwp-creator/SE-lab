"""M7 配送：配送单生成后的指派与抢单、取餐、送达、失败与撤回。

并发抢单的裁决在数据库：deliveries 的状态 CAS 只有一个事务能成功，
另一个拿到 409「该单已被接走」（REQ-009 异常情况 1），这与实验二通信图一致。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import (
    ORDER_STATUS_LABELS,
    DeliveryStatus,
    LogType,
    OrderEvent,
    OrderStatus,
    Role,
)
from domain.errors import Conflict, Forbidden, NotFound, ValidationError
from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import parse_db, to_db

FAIL_REASONS = ("联系不上顾客", "地址错误", "顾客拒收", "其他")
PICKUP_VOID_PREFIX = "改为自取"


class DeliveryService(BaseService):
    """配送服务。"""

    def _load(self, conn: sqlite3.Connection, delivery_no: str) -> tuple[sqlite3.Row,
                                                                      sqlite3.Row]:
        """取配送单与订单，任一不存在即 404。"""
        delivery = repo.delivery_by_no(conn, delivery_no)
        if delivery is None:
            raise NotFound("配送单不存在")
        order = repo.order_by_id(conn, int(delivery["order_id"]))
        if order is None:
            raise NotFound("订单不存在")
        return delivery, order

    def pool(self, conn: sqlite3.Connection, account: Account) -> list[sqlite3.Row]:
        """抢单池，仅配送人员可见。"""
        if account.role != Role.RIDER:
            raise Forbidden("只有配送人员可以查看抢单池")
        return repo.delivery_pool(conn, limit=20)

    def tasks(self, conn: sqlite3.Connection, account: Account) -> list[sqlite3.Row]:
        """我的任务。"""
        if account.role != Role.RIDER:
            raise Forbidden("只有配送人员可以查看配送任务")
        return repo.deliveries_of_rider(conn, account.id)

    def assign(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
               rider_id: int, ip: str = "") -> dict[str, Any]:
        """商家指派：配送单从待接单变为已接单，订单同时进入配送中。"""
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以指派配送人员")
        delivery, order = self._load(conn, delivery_no)
        if repo.shop_by_merchant(conn, account.id, int(order["shop_id"])) is None:
            raise NotFound("配送单不存在")
        rider = repo.account_by_id(conn, rider_id)
        if rider is None or rider["role"] != Role.RIDER or rider["status"] != "active":
            raise ValidationError("指定账号不是可用的配送人员")
        if delivery["status"] == DeliveryStatus.ASSIGNED and \
                int(delivery["rider_id"] or 0) == rider_id:
            return {"delivery_no": delivery_no, "result": "idempotent"}
        if delivery["status"] != DeliveryStatus.WAITING:
            raise Conflict("该配送单已被接走或不可指派")
        return self._bind(conn, delivery, order, rider_id, actor=account, ip=ip)

    def grab(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
             ip: str = "") -> dict[str, Any]:
        """配送人员抢单：并发时只有一人成功。"""
        if account.role != Role.RIDER:
            raise ValidationError("只有配送人员可以抢单")
        delivery, order = self._load(conn, delivery_no)
        if delivery["status"] == DeliveryStatus.ASSIGNED and \
                int(delivery["rider_id"] or 0) == account.id:
            return {"delivery_no": delivery_no, "result": "idempotent"}
        if delivery["status"] != DeliveryStatus.WAITING:
            raise Conflict("该单已被接走")
        return self._bind(conn, delivery, order, account.id, actor=account, ip=ip)

    def _bind(self, conn: sqlite3.Connection, delivery: sqlite3.Row, order: sqlite3.Row,
              rider_id: int, *, actor: Account, ip: str) -> dict[str, Any]:
        """把配送单绑定到配送人员，并推动订单从待配送进入配送中。"""
        now = to_db(self.clock.now())
        bound = repo.update_delivery_cas(
            conn, int(delivery["id"]), str(delivery["status"]), str(DeliveryStatus.ASSIGNED),
            {"rider_id": rider_id, "assigned_at": now},
        )
        if not bound:
            raise Conflict("该单已被接走")
        # 撤回指派后的重新分配：订单已在配送中，不再触发订单级转换（状态机无回边）
        if order["status"] == OrderStatus.DELIVERING:
            new_order = order
        else:
            new_order = self.services.order.apply_event(
                conn, order, OrderEvent.DELIVERY_ASSIGNED, actor_id=actor.id,
                actor_role=actor.role, extra={},
            )
        rider = repo.account_by_id(conn, rider_id)
        self.services.audit.record(
            conn, actor_id=actor.id, actor_role=actor.role, log_type=LogType.ASSIGN,
            target_type="order", target_no=str(order["order_no"]),
            after={"delivery_no": str(delivery["delivery_no"]), "rider": rider["name"]},
            ip=ip,
        )
        self.services.notify.safe_push(
            conn, rider_id, "有新的配送任务",
            f"订单 {order['order_no']} 已分配给 {rider['name']}，请尽快到店取餐。",
            str(order["order_no"]),
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "骑手已接单",
            f"订单 {order['order_no']} 由 {rider['name']} 配送。", str(order["order_no"]),
        )
        return {"delivery_no": str(delivery["delivery_no"]), "result": "assigned",
                "order_status": str(new_order["status"])}

    def pick(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
             pick_code: str, ip: str = "") -> dict[str, Any]:
        """到店取餐：校验取餐码后配送单进入配送中。"""
        delivery, order = self._load(conn, delivery_no)
        self._require_rider_owner(account, delivery)
        if delivery["status"] != DeliveryStatus.ASSIGNED:
            raise Conflict("配送单当前状态不能取餐")
        if str(pick_code or "").strip() != str(delivery["pick_code"]):
            raise ValidationError("取餐码不正确")
        now = to_db(self.clock.now())
        if not repo.update_delivery_cas(conn, int(delivery["id"]),
                                        str(DeliveryStatus.ASSIGNED),
                                        str(DeliveryStatus.PICKED), {"picked_at": now}):
            raise Conflict("配送单状态已变更")
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.PICK,
            target_type="order", target_no=str(order["order_no"]),
            after={"delivery_no": delivery_no}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "骑手已取餐",
            f"订单 {order['order_no']} 已取餐，正在配送。", str(order["order_no"]),
        )
        return {"result": "picked", "delivery_no": delivery_no}

    def deliver(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
                ip: str = "") -> dict[str, Any]:
        """送达：订单转已完成，记录送达时间。"""
        delivery, order = self._load(conn, delivery_no)
        self._require_rider_owner(account, delivery)
        allowed = delivery["status"] == DeliveryStatus.PICKED or (
            delivery["status"] == DeliveryStatus.VOID
            and str(delivery["void_reason"] or "").startswith(PICKUP_VOID_PREFIX)
        )
        if not allowed:
            raise Conflict("配送单当前状态不能送达")
        now = to_db(self.clock.now())
        new_order = self.services.order.apply_event(
            conn, order, OrderEvent.RIDER_DELIVERED, actor_id=account.id,
            actor_role=account.role, extra={"delivered_at": now},
        )
        repo.update(conn, "deliveries", int(delivery["id"]),
                    {"status": str(DeliveryStatus.DELIVERED), "delivered_at": now})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.DELIVER,
            target_type="order", target_no=str(order["order_no"]),
            before={"status": str(order["status"])},
            after={"status": str(new_order["status"])}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "订单已完成",
            f"订单 {order['order_no']} 已送达，感谢使用校园食刻。", str(order["order_no"]),
        )
        return {"result": "delivered", "order_status": str(new_order["status"])}

    def fail(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
             reason: str, ip: str = "") -> dict[str, Any]:
        """配送失败：必须选原因，订单取消并全额退款（REQ-010）。"""
        delivery, order = self._load(conn, delivery_no)
        self._require_rider_owner(account, delivery)
        if reason not in FAIL_REASONS:
            raise ValidationError("配送失败必须选择原因：" + "、".join(FAIL_REASONS))
        if delivery["status"] not in (DeliveryStatus.PICKED, DeliveryStatus.ASSIGNED):
            raise Conflict("配送单当前状态不能标记失败")
        now = to_db(self.clock.now())
        new_order = self.services.order.apply_event(
            conn, order, OrderEvent.DELIVERY_FAILED, actor_id=account.id,
            actor_role=account.role,
            extra={"cancelled_at": now, "cancel_reason": f"配送失败：{reason}",
                   "cancel_by": account.role},
        )
        repo.update(conn, "deliveries", int(delivery["id"]),
                    {"status": str(DeliveryStatus.FAILED), "fail_reason": reason})
        self.services.order.release_stock(conn, int(order["id"]))
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.DELIVER_FAIL, target_type="order",
            target_no=str(order["order_no"]),
            before={"status": str(order["status"])},
            after={"status": str(new_order["status"]), "reason": reason}, ip=ip,
        )
        self.services.order.start_refund(
            conn, new_order, reason=f"配送失败：{reason}", actor_id=account.id,
            actor_role=account.role, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "配送失败，已退款",
            f"订单 {order['order_no']} 配送失败（{reason}），已发起全额退款。",
            str(order["order_no"]),
        )
        return {"result": "failed", "order_status": str(new_order["status"])}

    def switch_to_pickup(self, conn: sqlite3.Connection, account: Account,
                         delivery_no: str, ip: str = "") -> dict[str, Any]:  # pylint: disable=unused-argument
        """改为自取：订单不退款，配送单作废并记录原因（REQ-010 异常情况 1）。"""
        delivery, order = self._load(conn, delivery_no)
        self._require_rider_owner(account, delivery)
        if delivery["status"] not in (DeliveryStatus.ASSIGNED, DeliveryStatus.PICKED):
            raise Conflict("配送单当前状态不能改为自取")
        repo.update(conn, "deliveries", int(delivery["id"]),
                    {"status": str(DeliveryStatus.VOID),
                     "void_reason": f"{PICKUP_VOID_PREFIX}：顾客到店取餐"})
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        self.services.notify.safe_push(
            conn, int(shop["merchant_id"]), "顾客改为自取",
            f"订单 {order['order_no']} 改为到店自取，配送单已作废。",
            str(order["order_no"]),
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "请到店取餐",
            f"订单 {order['order_no']} 已改为到店自取。", str(order["order_no"]),
        )
        return {"result": "pickup", "delivery_no": delivery_no}

    def withdraw(self, conn: sqlite3.Connection, account: Account, delivery_no: str,
                 ip: str = "") -> dict[str, Any]:
        """撤回指派：配送单回到抢单池，订单保持配送中（避免状态机出现未定义回边）。"""
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以撤回指派")
        delivery, order = self._load(conn, delivery_no)
        if repo.shop_by_merchant(conn, account.id, int(order["shop_id"])) is None:
            raise NotFound("配送单不存在")
        if delivery["status"] != DeliveryStatus.ASSIGNED or delivery["rider_id"] is None:
            raise Conflict("只有已指派且未取餐的配送单可以撤回")
        repo.update(conn, "deliveries", int(delivery["id"]),
                    {"status": str(DeliveryStatus.WAITING), "rider_id": None,
                     "assigned_at": None})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.ASSIGN,
            target_type="order", target_no=str(order["order_no"]),
            after={"action": "withdraw", "delivery_no": delivery_no}, ip=ip,
        )
        return {"result": "withdrawn", "delivery_no": delivery_no}

    def scan_overdue(self, conn: sqlite3.Connection) -> int:
        """10 分钟未到店取餐标记超时并提醒（REQ-009 异常情况 4）。"""
        now = self.clock.now()
        rows = repo.many(
            conn,
            "SELECT dv.*, o.order_no, o.shop_id FROM deliveries dv"
            " JOIN orders o ON o.id = dv.order_id"
            " WHERE dv.status = 'assigned' AND dv.overdue_notified_at IS NULL",
        )
        count = 0
        for row in rows:
            assigned = parse_db(row["assigned_at"])
            if assigned is None:
                continue
            if (now - assigned).total_seconds() < self.settings.pick_timeout_seconds:
                continue
            repo.update(conn, "deliveries", int(row["id"]),
                        {"overdue_notified_at": to_db(now)})
            shop = repo.shop_by_id(conn, int(row["shop_id"]))
            self.services.notify.safe_push(
                conn, int(row["rider_id"] or 0), "取餐超时提醒",
                f"配送单 {row['delivery_no']} 已接单 10 分钟仍未到店取餐。",
                str(row["order_no"]),
            )
            self.services.notify.safe_push(
                conn, int(shop["merchant_id"]), "骑手取餐超时",
                f"配送单 {row['delivery_no']} 超过 10 分钟未取餐，可撤回重新分配。",
                str(row["order_no"]),
            )
            count += 1
        return count

    @staticmethod
    def _require_rider_owner(account: Account, delivery: sqlite3.Row) -> None:
        """配送单归属校验：不是自己的任务一律 403。"""
        if account.role != Role.RIDER:
            raise ValidationError("只有配送人员可以执行配送动作")
        if delivery["status"] == DeliveryStatus.FAILED:
            raise Conflict("配送单已标记失败")
        if delivery["rider_id"] is None or int(delivery["rider_id"]) != account.id:
            raise Forbidden("这不是分配给您的配送单")

    @staticmethod
    def status_of(order_status: str) -> str:
        """订单状态中文名（界面用）。"""
        return ORDER_STATUS_LABELS.get(str(order_status), str(order_status))

    @staticmethod
    def is_waiting(delivery: sqlite3.Row) -> bool:
        """是否仍在抢单池。"""
        return delivery["status"] == DeliveryStatus.WAITING

    @staticmethod
    def is_delivered(order_status: str) -> bool:
        """订单是否已完结。"""
        return order_status == OrderStatus.COMPLETED
