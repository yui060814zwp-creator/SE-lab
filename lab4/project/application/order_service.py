"""M4 订单：下单事务、订单状态机的唯一出口、取消与退款、查询与详情。

本模块是实验二活动图与状态图的落地处：
- submit 在一个事务内完成"校验营业与范围 → 扣库存 → 固化快照 → 建单 → 写日志"；
- 所有状态变更只能走 apply_event，保证转换表是唯一裁决点；
- 取消按状态区分处理，退款单失败时进人工队列，订单停在已取消（REQ-011）。
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from application.base import BaseService
from domain import order_machine
from domain.enums import (
    ORDER_STATUS_LABELS,
    ROLE_LABELS,
    DeliveryType,
    LogType,
    OrderEvent,
    OrderStatus,
    RefundStatus,
    Role,
)
from domain.errors import Conflict, NotFound, ValidationError
from domain.models import Account, Address, Shop
from domain.money import yuan
from domain.policy import delivery_address_visible, mask_phone
from infrastructure import repositories as repo
from infrastructure.clock import local_full, to_db
from infrastructure.payment_gateway import PaymentIntent
from infrastructure.security import new_order_no

# 4 类拒单原因（REQ-008）
REJECT_REASONS = ("缺货", "打烊", "地址超范围", "其他")


@dataclass
class SubmitResult:
    """下单结果：首次创建或命中幂等键。"""

    order_no: str
    order: sqlite3.Row
    intent: PaymentIntent | None
    first: bool
    cart_changed: bool


class OrderService(BaseService):
    """订单服务。"""

    # ------------------------------------------------------------------
    # 状态机唯一出口
    # ------------------------------------------------------------------
    def apply_event(self, conn: sqlite3.Connection, order: sqlite3.Row, event: str,
                    *, actor_id: int, actor_role: str,
                    extra: dict[str, Any] | None = None) -> sqlite3.Row:
        """校验转换表与角色，CAS 改写订单状态并追加流水。"""
        target = order_machine.transition(str(order["status"]), str(event), actor_role)
        fields = dict(extra or {})
        if not repo.transition_order(conn, int(order["id"]), str(order["status"]),
                                     str(target), fields):
            raise Conflict("订单状态已变更，请刷新后重试")
        repo.insert(
            conn, "order_ledger",
            {
                "order_id": int(order["id"]),
                "from_status": str(order["status"]),
                "to_status": str(target),
                "event": str(event),
                "actor_id": actor_id,
                "actor_role": str(actor_role),
                "created_at": to_db(self.clock.now()),
            },
        )
        return repo.order_by_id(conn, int(order["id"]))

    # ------------------------------------------------------------------
    # 下单
    # ------------------------------------------------------------------
    def submit(self, conn: sqlite3.Connection, account: Account, *,
               idempotency_key: str, address_id: int | None = None,
               delivery_type: str = DeliveryType.DELIVERY, remark: str = "",
               ip: str = "") -> SubmitResult:
        """提交订单：同事务校验、扣库存、固化快照、建单。"""
        if account.role != Role.CUSTOMER:
            raise ValidationError("只有顾客可以下单")
        key = (idempotency_key or "").strip()
        if not key:
            raise ValidationError("缺少幂等键")
        cart = self.services.cart.view(conn, account)
        fingerprint = self._fingerprint(cart["items"])
        scope = f"order:{account.id}"
        cached = self.ctx.idempotency.reserve(conn, key, scope, self.clock.now())
        if cached:
            first_order = repo.order_by_no(conn, cached.get("order_no", ""))
            return SubmitResult(
                order_no=cached.get("order_no", ""),
                order=first_order,
                intent=None,
                first=True,
                cart_changed=cached.get("fingerprint") != fingerprint,
            )
        if not cart["items"]:
            raise ValidationError("购物车为空，请先选择菜品")
        shop = Shop.from_row(cart["shop"])
        self.services.shop.assert_can_order(shop)
        address = self._resolve_address(conn, account, address_id, delivery_type, shop)
        total = self._deduct_stock(conn, cart["items"])
        fee = self._delivery_fee(delivery_type)
        total += fee
        order_no = self._next_order_no(conn)
        now = to_db(self.clock.now())
        order_id = repo.insert(
            conn, "orders",
            {
                "order_no": order_no,
                "customer_id": account.id,
                "shop_id": shop.id,
                "status": str(OrderStatus.PENDING_PAYMENT),
                "total_cents": total,
                "delivery_fee_cents": fee,
                "delivery_type": str(delivery_type),
                "remark": remark.strip()[:100],
                "address_snapshot": address[0],
                "contact_snapshot": address[1],
                "phone_snapshot": address[2],
                "idempotency_key": key,
                "created_at": now,
            },
        )
        for item in cart["items"]:
            repo.insert(
                conn, "order_items",
                {
                    "order_id": order_id,
                    "dish_id": int(item["dish_id"]),
                    "spec_id": int(item["spec_id"]),
                    "dish_name": item["dish_name"],
                    "spec_name": item["spec_name"],
                    "unit_price_cents": int(item["price_cents"]),
                    "qty": int(item["qty"]),
                    "amount_cents": int(item["price_cents"]) * int(item["qty"]),
                },
            )
        repo.insert(
            conn, "order_ledger",
            {
                "order_id": order_id,
                "from_status": "",
                "to_status": str(OrderStatus.PENDING_PAYMENT),
                "event": "order_created",
                "actor_id": account.id,
                "actor_role": account.role,
                "created_at": now,
            },
        )
        conn.execute("DELETE FROM cart_items WHERE customer_id = ?", (account.id,))
        intent = self.ctx.gateway.create_payment(order_no, total)
        repo.insert(
            conn, "payments",
            {
                "order_id": order_id,
                "channel": intent.channel,
                "channel_txn_no": intent.txn_no,
                "amount_cents": total,
                "status": "pending",
                "created_at": now,
                "paid_at": None,
            },
        )
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.ORDER_SUBMIT, target_type="order", target_no=order_no,
            after={"total_cents": total, "items": len(cart["items"])}, ip=ip,
        )
        self.ctx.idempotency.complete(
            conn, key, scope,
            {"order_no": order_no, "fingerprint": fingerprint}, self.clock.now(),
        )
        self.services.notify.safe_push(
            conn, shop.merchant_id, "有新的待支付订单",
            f"订单 {order_no} 已生成，等待顾客支付。", order_no,
        )
        return SubmitResult(
            order_no=order_no, order=repo.order_by_no(conn, order_no),
            intent=intent, first=False, cart_changed=False,
        )

    @staticmethod
    def _fingerprint(items: list[dict[str, Any]]) -> str:
        """购物车内容指纹，用于识别"同一幂等键但内容已变化"。"""
        raw = "|".join(f"{item['spec_id']}:{item['qty']}" for item in items)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _resolve_address(self, conn: sqlite3.Connection, account: Account,
                         address_id: int | None, delivery_type: str,
                         shop: Shop) -> tuple[str, str, str]:
        """返回（地址快照, 联系人快照, 手机号快照）；自取时快照为店铺地址。"""
        if str(delivery_type) == DeliveryType.PICKUP:
            return (f"到店自取：{shop.address}", account.name, account.phone)
        if not address_id:
            raise ValidationError("请选择收货地址")
        row = repo.address_by_id(conn, int(address_id), account.id)
        if row is None:
            raise NotFound("地址不存在")
        address = Address.from_row(row)
        check = self.services.address.check_delivery(address, shop)
        if check["out_of_range"]:
            raise ValidationError(check["message"], detail={"pickup_available": True})
        # 只存地址详情；联系人与手机号各自存快照，便于按角色分别脱敏
        return (address.detail, address.contact, address.phone)

    def _deduct_stock(self, conn: sqlite3.Connection, items: list[dict[str, Any]]) -> int:
        """逐行 CAS 扣库存，任一行失败整单回滚并返回缺货项（REQ-007 异常情况 1）。"""
        total = 0
        for item in items:
            if not item["available"]:
                raise Conflict(f"{item['dish_name']}（{item['spec_name']}）"
                               f"{item['unavailable_reason']}，请调整后再下单")
            if not repo.decrement_stock(conn, int(item["spec_id"]), int(item["qty"])):
                raise Conflict(f"{item['dish_name']}（{item['spec_name']}）库存不足，"
                               "已售罄")
            total += int(item["price_cents"]) * int(item["qty"])
        return total

    def _delivery_fee(self, delivery_type: str) -> int:
        """自取不收配送费。"""
        return 0 if str(delivery_type) == DeliveryType.PICKUP else self.settings.delivery_fee_cents

    def _next_order_no(self, conn: sqlite3.Connection) -> str:
        """生成不重复的订单号（唯一索引兜底）。"""
        for _ in range(8):
            candidate = new_order_no("CB")
            if repo.order_by_no(conn, candidate) is None:
                return candidate
        raise Conflict("订单号生成冲突，请重试")

    # ------------------------------------------------------------------
    # 取消与退款
    # ------------------------------------------------------------------
    def cancel(self, conn: sqlite3.Connection, account: Account, order_no: str, *,
               reason: str = "", ip: str = "") -> dict[str, Any]:
        """按状态与角色区分取消处理（REQ-011）。"""
        order = self.load_for_actor(conn, account, order_no)
        status = str(order["status"])
        if account.role == Role.CUSTOMER:
            if status == OrderStatus.PENDING_PAYMENT:
                return self._close_unpaid(conn, order, OrderEvent.CUSTOMER_CANCEL,
                                          account, "顾客取消未支付订单", ip)
            if status == OrderStatus.PENDING_ACCEPT:
                return self._cancel_with_refund(
                    conn, order, OrderEvent.CUSTOMER_CANCEL_PENDING_ACCEPT, account,
                    reason or "顾客取消", ip,
                )
            if status in (OrderStatus.PREPARING, OrderStatus.PENDING_DELIVERY,
                          OrderStatus.DELIVERING):
                return self.request_cancel(conn, account, order_no, reason)
            raise Conflict("当前状态不允许取消")
        if account.role == Role.MERCHANT:
            if status == OrderStatus.PENDING_ACCEPT:
                raise ValidationError("待接单订单请使用「拒单」并选择原因")
            if status == OrderStatus.PREPARING:
                return self._cancel_with_refund(
                    conn, order, OrderEvent.MERCHANT_AGREE_CANCEL, account,
                    reason or "商家同意顾客取消申请", ip,
                )
            if status == OrderStatus.PENDING_DELIVERY:
                return self._cancel_with_refund(
                    conn, order, OrderEvent.MERCHANT_CANCEL, account,
                    reason or "无人可派，商家取消", ip,
                )
            if status == OrderStatus.DELIVERING:
                raise ValidationError("配送中订单请由配送人员走「配送失败」流程")
            raise Conflict("当前状态不允许取消")
        raise ValidationError("该角色不能取消订单")

    def _close_unpaid(self, conn: sqlite3.Connection, order: sqlite3.Row, event: str,
                      account: Account | None, reason: str, ip: str = "",
                      actor_id: int | None = None,
                      actor_role: str | None = None) -> dict[str, Any]:
        """关闭未支付订单：释放库存，不产生退款。"""
        owner_id = actor_id if actor_id is not None else (account.id if account else 0)
        role = actor_role or (account.role if account else Role.SYSTEM)
        new = self.apply_event(
            conn, order, event, actor_id=owner_id, actor_role=role,
            extra={"cancelled_at": to_db(self.clock.now()), "cancel_reason": reason,
                   "cancel_by": role},
        )
        self.release_stock(conn, int(order["id"]))
        self.services.audit.record(
            conn, actor_id=owner_id, actor_role=role, log_type=LogType.CANCEL,
            target_type="order", target_no=str(order["order_no"]),
            before={"status": str(order["status"])},
            after={"status": str(new["status"]), "reason": reason}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "订单已关闭",
            f"订单 {order['order_no']} 已关闭，库存已释放。", str(order["order_no"]),
        )
        return {"mode": "closed", "order_no": str(order["order_no"])}

    def _cancel_with_refund(self, conn: sqlite3.Connection, order: sqlite3.Row,
                            event: str, account: Account, reason: str,
                            ip: str) -> dict[str, Any]:
        """取消并全额退款：状态变更、库存释放、退款单同事务（REQ-021）。"""
        new = self.apply_event(
            conn, order, event, actor_id=account.id, actor_role=account.role,
            extra={"cancelled_at": to_db(self.clock.now()), "cancel_reason": reason,
                   "cancel_by": account.role},
        )
        self.release_stock(conn, int(order["id"]))
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.CANCEL,
            target_type="order", target_no=str(order["order_no"]),
            before={"status": str(order["status"])},
            after={"status": str(new["status"]), "reason": reason}, ip=ip,
        )
        refund = self.start_refund(conn, new, reason=reason, actor_id=account.id,
                                   actor_role=account.role, ip=ip)
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "订单已取消",
            f"订单 {order['order_no']} 已取消，退款处理中。", str(order["order_no"]),
        )
        return {
            "mode": "cancelled",
            "order_no": str(order["order_no"]),
            "refund_status": str(refund["status"]) if refund else "none",
        }

    def request_cancel(self, conn: sqlite3.Connection, account: Account, order_no: str,
                       reason: str = "") -> dict[str, Any]:
        """制作中与待配送：顾客只能提交取消申请，由商家决定（REQ-011）。

        配送中不再接受取消申请：状态机没有"配送中→已取消（商家同意）"的转换，
        此时只能由配送人员走"配送失败"流程，否则申请会停在无人能处理的死胡同。
        """
        order = self.load_for_actor(conn, account, order_no)
        if account.role != Role.CUSTOMER:
            raise ValidationError("只有顾客可以提交取消申请")
        if order["status"] not in (OrderStatus.PREPARING, OrderStatus.PENDING_DELIVERY):
            raise Conflict("当前状态不能提交取消申请")
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        self.services.notify.safe_push(
            conn, int(shop["merchant_id"]), "顾客申请取消",
            f"订单 {order_no}：{reason or '顾客申请取消，请尽快处理'}。",
            order_no,
        )
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.CANCEL,
            target_type="order", target_no=order_no,
            after={"action": "request_cancel", "reason": reason or "未填写"},
        )
        return {"mode": "request", "order_no": order_no,
                "message": "已提交取消申请，商家同意后自动全额退款"}

    def agree_cancel(self, conn: sqlite3.Connection, account: Account, order_no: str,
                     ip: str = "") -> dict[str, Any]:
        """商家同意顾客的取消申请。"""
        order = self.load_for_actor(conn, account, order_no)
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以同意取消申请")
        if order["status"] == OrderStatus.PREPARING:
            return self._cancel_with_refund(
                conn, order, OrderEvent.MERCHANT_AGREE_CANCEL, account, "商家同意取消", ip
            )
        if order["status"] == OrderStatus.PENDING_DELIVERY:
            return self._cancel_with_refund(
                conn, order, OrderEvent.CUSTOMER_CANCEL_AGREED, account, "商家同意取消", ip
            )
        raise Conflict("当前状态没有待处理的取消申请")

    def reject(self, conn: sqlite3.Connection, account: Account, order_no: str,
               reason: str, ip: str = "") -> dict[str, Any]:
        """商家拒单：必须选原因，拒单后自动全额退款（REQ-008）。"""
        order = self.load_for_actor(conn, account, order_no)
        if account.role != Role.MERCHANT:
            raise ValidationError("只有商家可以拒单")
        if reason not in REJECT_REASONS:
            raise ValidationError("拒单必须选择原因：" + "、".join(REJECT_REASONS))
        new = self.apply_event(
            conn, order, OrderEvent.MERCHANT_REJECT,
            actor_id=account.id, actor_role=account.role,
            extra={"cancelled_at": to_db(self.clock.now()),
                   "cancel_reason": f"商家拒单：{reason}", "cancel_by": account.role},
        )
        self.release_stock(conn, int(order["id"]))
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.REJECT,
            target_type="order", target_no=order_no,
            after={"reason": reason, "status": str(new["status"])}, ip=ip,
        )
        refund = self.start_refund(conn, new, reason=f"商家拒单：{reason}",
                                   actor_id=account.id, actor_role=account.role, ip=ip)
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "订单已被商家拒绝",
            f"订单 {order_no} 因「{reason}」取消，已发起全额退款。", order_no,
        )
        return {"mode": "rejected", "order_no": order_no,
                "refund_status": str(refund["status"]) if refund else "none"}

    def start_refund(self, conn: sqlite3.Connection, order: sqlite3.Row, *, reason: str,
                     actor_id: int = 0, actor_role: str = Role.SYSTEM,
                     allow_transition: bool = True, paid_now: bool = False,
                     ip: str = "") -> sqlite3.Row | None:
        """生成退款单并同步回执：成功则订单转已退款，失败则进人工队列。"""
        payment = repo.payment_by_order(conn, int(order["id"]))
        if payment is None:
            return None
        if payment["status"] != "paid" and not paid_now:
            return None
        existing = repo.refund_by_order(conn, int(order["id"]))
        if existing is not None:
            return existing
        now = to_db(self.clock.now())
        if paid_now and payment["status"] != "paid":
            repo.update(conn, "payments", int(payment["id"]),
                        {"status": "paid", "paid_at": now})
        refund_id = repo.insert(
            conn, "refunds",
            {
                "order_id": int(order["id"]),
                "payment_id": int(payment["id"]),
                "refund_no": new_order_no("RF"),
                "amount_cents": int(payment["amount_cents"]),
                "status": str(RefundStatus.REFUNDING),
                "reason": reason,
                "created_at": now,
            },
        )
        receipt = self.ctx.gateway.refund(str(order["order_no"]),
                                          str(payment["channel_txn_no"]),
                                          int(payment["amount_cents"]))
        if receipt.success:
            repo.update(conn, "refunds", refund_id,
                        {"status": str(RefundStatus.REFUNDED), "done_at": now,
                         "reason": f"{reason}（回执 {receipt.receipt_no}）"})
            fresh = repo.order_by_id(conn, int(order["id"]))
            if allow_transition and fresh["status"] == OrderStatus.CANCELLED:
                self.apply_event(conn, fresh, OrderEvent.REFUND_SUCCESS,
                                 actor_id=0, actor_role=Role.SYSTEM,
                                 extra={"refund_done_at": now})
            self.services.audit.record(
                conn, actor_id=actor_id, actor_role=actor_role, log_type=LogType.REFUND,
                target_type="order", target_no=str(order["order_no"]),
                after={"result": "success", "amount_cents": int(payment["amount_cents"]),
                       "receipt": receipt.receipt_no}, ip=ip,
            )
            self.services.notify.safe_push(
                conn, int(order["customer_id"]), "退款已完成",
                f"订单 {order['order_no']} 已全额退款 ¥{yuan(int(payment['amount_cents']))}。",
                str(order["order_no"]),
            )
        else:
            repo.update(conn, "refunds", refund_id,
                        {"status": str(RefundStatus.FAILED),
                         "fail_reason": receipt.fail_reason})
            self.services.audit.record(
                conn, actor_id=actor_id, actor_role=actor_role, log_type=LogType.REFUND,
                target_type="order", target_no=str(order["order_no"]),
                after={"result": "failed", "reason": receipt.fail_reason}, ip=ip,
            )
            for admin in repo.accounts_of_role(conn, Role.ADMIN):
                self.services.notify.safe_push(
                    conn, int(admin["id"]), "退款失败，需人工处理",
                    f"订单 {order['order_no']} 退款失败：{receipt.fail_reason}",
                    str(order["order_no"]),
                )
        return repo.one(conn, "SELECT * FROM refunds WHERE id = ?", (refund_id,))

    def release_stock(self, conn: sqlite3.Connection, order_id: int) -> None:
        """释放订单占用的库存（取消、超时关闭）。"""
        for row in repo.many(
            conn,
            "SELECT spec_id, SUM(qty) AS qty FROM order_items WHERE order_id = ?"
            " GROUP BY spec_id",
            (order_id,),
        ):
            repo.restore_stock(conn, int(row["spec_id"]), int(row["qty"]))

    # ------------------------------------------------------------------
    # 超时关闭（15 分钟未支付）
    # ------------------------------------------------------------------
    def close_unpaid_orders(self, conn: sqlite3.Connection) -> int:
        """扫描超时未支付订单，关闭并释放库存（REQ-007 异常情况 6）。"""
        now = self.clock.now()
        cutoff = now.timestamp() - self.settings.pay_timeout_seconds
        rows = repo.many(
            conn,
            "SELECT * FROM orders WHERE status = 'pending_payment'"
            " AND created_at <= ? ORDER BY id",
            (datetime.fromtimestamp(cutoff, tz=now.tzinfo).isoformat(timespec="seconds"),),
        )
        closed = 0
        for row in rows:
            try:
                self._close_unpaid(conn, row, OrderEvent.PAY_TIMEOUT, None,
                                   "超时 15 分钟未支付，系统关闭")
                closed += 1
            except Conflict:
                continue
        return closed

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def load_for_actor(self, conn: sqlite3.Connection, account: Account,
                       order_no: str) -> sqlite3.Row:
        """按角色校验可见性：不可见的订单一律"订单不存在"（REQ-012）。"""
        order = repo.order_with_shop(conn, order_no)
        if order is None:
            raise NotFound("订单不存在")
        if account.role == Role.ADMIN:
            return order
        if account.role == Role.CUSTOMER:
            if int(order["customer_id"]) != account.id:
                raise NotFound("订单不存在")
            return order
        if account.role == Role.MERCHANT:
            if repo.shop_by_merchant(conn, account.id, int(order["shop_id"])) is None:
                raise NotFound("订单不存在")
            return order
        delivery = repo.delivery_by_order(conn, int(order["id"]))
        if delivery is None or delivery["rider_id"] is None or \
                int(delivery["rider_id"]) != account.id:
            raise NotFound("订单不存在")
        return order

    def scope_for(self, account: Account, *,
                  statuses: tuple[str, ...] = (), date_from: str = "",
                  date_to: str = "", amount_min: int | None = None,
                  amount_max: int | None = None, order_no: str = "",
                  phone_tail: str = "", page: int = 1) -> repo.OrderScope:
        """按角色生成查询范围，四类角色共用一套筛选。"""
        scope = repo.OrderScope(
            statuses=statuses, date_from=date_from, date_to=date_to,
            amount_min=amount_min, amount_max=amount_max, order_no=order_no,
            phone_tail=phone_tail, limit=self.settings.page_size,
            offset=(max(1, page) - 1) * self.settings.page_size,
        )
        if account.role == Role.CUSTOMER:
            scope.customer_id = account.id
        elif account.role == Role.MERCHANT:
            scope.extra_sql = "o.shop_id IN (SELECT id FROM shops WHERE merchant_id = ?)"
            scope.extra_params = (account.id,)
        elif account.role == Role.RIDER:
            scope.rider_id = account.id
        return scope

    def list_orders(self, conn: sqlite3.Connection, account: Account,
                    **filters: Any) -> dict[str, Any]:
        """订单列表 + 分页信息。"""
        scope = self.scope_for(account, **filters)
        rows, total = repo.orders_query(conn, scope)
        page = max(1, int(filters.get("page", 1)))
        return {
            "orders": rows,
            "total": total,
            "page": page,
            "pages": max(1, (total + scope.limit - 1) // scope.limit),
            "page_size": scope.limit,
        }

    def detail(self, conn: sqlite3.Connection, account: Account,
               order_no: str) -> dict[str, Any]:
        """订单详情：按角色脱敏，含明细、流水、支付、退款、配送。"""
        order = self.load_for_actor(conn, account, order_no)
        order_id = int(order["id"])
        items = repo.order_items(conn, order_id)
        ledger = repo.ledger_of_order(conn, order_id)
        payment = repo.payment_by_order(conn, order_id)
        refund = repo.refund_by_order(conn, order_id)
        delivery = repo.delivery_by_order(conn, order_id)
        rider = None
        if delivery is not None and delivery["rider_id"]:
            rider = repo.account_by_id(conn, int(delivery["rider_id"]))
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        address_visible = self._address_visible(account, delivery)
        return {
            "order": order,
            "items": items,
            "ledger": ledger,
            "payment": payment,
            "refund": refund,
            "delivery": delivery,
            "rider": rider,
            "shop": shop,
            "total_yuan": yuan(int(order["total_cents"])),
            "fee_yuan": yuan(int(order["delivery_fee_cents"])),
            "contact": self._mask(account, order, delivery, "contact"),
            "phone": self._mask(account, order, delivery, "phone"),
            "address": order["address_snapshot"] if address_visible
            else "地址在配送结束后不可见",
            "address_visible": address_visible,
            "actions": self.available_actions(account, order, delivery),
        }

    def _address_visible(self, account: Account,
                         delivery: sqlite3.Row | None) -> bool:
        """地址可见性：顾客与管理员可见；配送人员受配送状态与 1 小时限制。"""
        if account.role in (Role.CUSTOMER, Role.ADMIN, Role.MERCHANT):
            return True
        if delivery is None:
            return False
        return delivery_address_visible(str(delivery["status"]),
                                        delivery["delivered_at"], self.clock.now())

    @staticmethod
    def _mask(account: Account, order: sqlite3.Row, delivery: sqlite3.Row | None,
              field: str) -> str:
        """按角色脱敏联系人与手机号（REQ-017）。"""
        raw = order["contact_snapshot"] if field == "contact" else order["phone_snapshot"]
        if account.role == Role.CUSTOMER:
            return str(raw)
        if account.role == Role.ADMIN:
            return str(raw)
        if account.role == Role.MERCHANT:
            return mask_phone(str(raw)) if field == "phone" else str(raw)[:1] + "**"
        visible = delivery is not None and delivery["status"] in ("assigned", "picked")
        if field == "phone":
            return str(raw) if visible else mask_phone(str(raw))
        return str(raw)[:1] + "**" if not visible else str(raw)

    @staticmethod
    def available_actions(account: Account, order: sqlite3.Row,
                          delivery: sqlite3.Row | None) -> list[dict[str, str]]:
        """当前角色在当前状态下可执行的动作，界面按钮由它生成。"""
        status = str(order["status"])
        actions: list[dict[str, str]] = []
        if account.role == Role.CUSTOMER:
            if status == OrderStatus.PENDING_PAYMENT:
                actions.append({"action": "pay", "label": "去支付"})
                actions.append({"action": "cancel", "label": "取消订单"})
            elif status == OrderStatus.PENDING_ACCEPT:
                actions.append({"action": "cancel", "label": "取消并退款"})
            elif status in (OrderStatus.PREPARING, OrderStatus.PENDING_DELIVERY):
                actions.append({"action": "request_cancel", "label": "申请取消"})
        elif account.role == Role.MERCHANT:
            if status == OrderStatus.PENDING_ACCEPT:
                actions.append({"action": "accept", "label": "接单"})
                actions.append({"action": "reject", "label": "拒单"})
            elif status == OrderStatus.PREPARING:
                actions.append({"action": "serve", "label": "出餐"})
                actions.append({"action": "agree_cancel", "label": "同意取消"})
            elif status == OrderStatus.PENDING_DELIVERY:
                if order["delivery_type"] == DeliveryType.PICKUP:
                    actions.append({"action": "pickup_done", "label": "顾客已取餐"})
                else:
                    actions.append({"action": "assign", "label": "指派骑手"})
                actions.append({"action": "cancel", "label": "取消订单"})
        elif account.role == Role.RIDER and delivery is not None:
            if delivery["status"] == "assigned":
                actions.append({"action": "pick", "label": "取餐"})
                actions.append({"action": "switch_pickup", "label": "改为自取"})
            elif delivery["status"] == "picked":
                actions.append({"action": "deliver", "label": "送达"})
                actions.append({"action": "fail", "label": "配送失败"})
            elif delivery["status"] == "void" and \
                    str(delivery["void_reason"] or "").startswith("改为自取"):
                # 改为自取后配送单作废，但订单仍在配送中，由骑手确认送达收尾
                actions.append({"action": "deliver", "label": "送达"})
        return actions

    @staticmethod
    def status_label(status: str) -> str:
        """状态中文名，供界面直接使用。"""
        return ORDER_STATUS_LABELS.get(str(status), str(status))

    @staticmethod
    def role_label(role: str) -> str:
        """角色中文名。"""
        return ROLE_LABELS.get(str(role), str(role))

    @staticmethod
    def time_text(value: str | None) -> str:
        """时间展示。"""
        return local_full(value)
