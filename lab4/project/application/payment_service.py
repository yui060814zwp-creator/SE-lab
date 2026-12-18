"""M5 支付与退款：回调验签、回调幂等、超时支付退款与退款回执。

回调处理的顺序是不可调换的（实验二图 10）：
先验签防伪造 → 再按渠道交易号判重 → 最后才写状态；
任何一步失败都不改订单状态，但都会留下一条支付结果日志。
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from application.base import BaseService
from domain.enums import LogType, OrderStatus, RefundStatus, Role
from domain.errors import Conflict, NotFound, PaymentError
from domain.models import Account
from domain.money import yuan
from infrastructure import repositories as repo
from infrastructure.clock import local_text, parse_db, to_db


class PaymentService(BaseService):
    """支付与退款服务。"""

    def intent(self, conn: sqlite3.Connection, account: Account,
               order_no: str) -> dict[str, Any]:
        """支付页所需信息：金额、渠道、交易号、签名与剩余支付时间。"""
        order = self.services.order.load_for_actor(conn, account, order_no)
        payment = repo.payment_by_order(conn, int(order["id"]))
        if payment is None:
            raise NotFound("支付单不存在")
        now = self.clock.now()
        created = parse_db(order["created_at"])
        deadline = created + timedelta(seconds=self.settings.pay_timeout_seconds)
        remaining = max(0, int((deadline - now).total_seconds())) if created else 0
        return {
            "order": order,
            "channel": str(payment["channel"]),
            "txn_no": str(payment["channel_txn_no"]),
            "amount_cents": int(payment["amount_cents"]),
            "amount_yuan": yuan(int(payment["amount_cents"])),
            "signature": self.ctx.gateway.sign(str(order["order_no"]),
                                               str(payment["channel_txn_no"]),
                                               int(payment["amount_cents"])),
            "status": str(payment["status"]),
            "remaining_seconds": remaining,
            "deadline_text": local_text(to_db(deadline)),
            "sandbox": self.ctx.gateway.name == "sandbox",
        }

    def sandbox_pay(self, conn: sqlite3.Connection, account: Account, order_no: str,
                    ip: str = "") -> dict[str, Any]:
        """沙箱支付：用真实签名走一遍完整回调，验证"只认服务端回调"这条规则。"""
        info = self.intent(conn, account, order_no)
        return self.callback(
            conn,
            order_no=order_no,
            txn_no=info["txn_no"],
            amount_cents=info["amount_cents"],
            signature=info["signature"],
            ip=ip,
        )

    def callback(self, conn: sqlite3.Connection, *, order_no: str, txn_no: str,
                 amount_cents: int, signature: str, ip: str = "") -> dict[str, Any]:
        """支付平台服务端回调。"""
        order = repo.order_by_no(conn, order_no)
        if order is None:
            raise NotFound("订单不存在")
        try:
            self.ctx.gateway.verify_callback(order_no, txn_no, amount_cents, signature)
        except PaymentError:
            self.services.audit.record(
                conn, actor_id=0, actor_role=Role.SYSTEM, log_type=LogType.PAY_RESULT,
                target_type="order", target_no=order_no,
                after={"result": "signature_failed"}, ip=ip,
            )
            raise
        payment = repo.payment_by_txn(conn, self.ctx.gateway.name, txn_no)
        if payment is None:
            raise NotFound("支付单不存在")
        if int(payment["order_id"]) != int(order["id"]):
            self.services.audit.record(
                conn, actor_id=0, actor_role=Role.SYSTEM, log_type=LogType.PAY_RESULT,
                target_type="order", target_no=order_no,
                after={"result": "payment_order_mismatch",
                       "payment_id": int(payment["id"])}, ip=ip,
            )
            raise PaymentError("支付单与订单不匹配，回调已拒绝")
        if payment["status"] == "paid":
            # 重复回调：按幂等处理，不改任何状态（REQ-007 异常情况 4）
            return {"result": "idempotent", "order_no": order_no}
        if int(amount_cents) != int(order["total_cents"]):
            self.services.audit.record(
                conn, actor_id=0, actor_role=Role.SYSTEM, log_type=LogType.PAY_RESULT,
                target_type="order", target_no=order_no,
                after={"result": "amount_mismatch",
                       "expected": int(order["total_cents"]), "got": int(amount_cents)},
                ip=ip,
            )
            raise PaymentError("回调金额与订单金额不一致，已记录异常")
        now = to_db(self.clock.now())
        if order["status"] == OrderStatus.CLOSED:
            # 超时后到达的回调：判定为超时支付，自动发起退款（REQ-007 异常情况 6）
            refund = self.services.order.start_refund(
                conn, order, reason="超时支付自动退款", allow_transition=False,
                paid_now=True, ip=ip,
            )
            self.services.notify.safe_push(
                conn, int(order["customer_id"]), "超时支付已退款",
                f"订单 {order_no} 在关闭后收到支付，已自动发起退款。", order_no,
            )
            return {"result": "late_payment_refunded", "order_no": order_no,
                    "refund_status": str(refund["status"]) if refund else "none"}
        fresh = repo.order_by_id(conn, int(order["id"]))
        if fresh["status"] != OrderStatus.PENDING_PAYMENT:
            raise Conflict("订单状态已变更，回调未生效")
        new = self.services.order.apply_event(
            conn, fresh, "pay_success", actor_id=0, actor_role=Role.SYSTEM,
            extra={"paid_at": now},
        )
        repo.update(conn, "payments", int(payment["id"]), {"status": "paid", "paid_at": now})
        shop = repo.shop_by_id(conn, int(order["shop_id"]))
        self.services.audit.record(
            conn, actor_id=0, actor_role=Role.SYSTEM, log_type=LogType.PAY_RESULT,
            target_type="order", target_no=order_no,
            before={"status": str(fresh["status"])}, after={"result": "paid",
                                                            "status": str(new["status"])},
            ip=ip,
        )
        self.services.notify.safe_push(
            conn, int(shop["merchant_id"]), "新订单待接单",
            f"订单 {order_no} 已支付 ¥{yuan(int(order['total_cents']))}，请 5 分钟内处理。",
            order_no,
        )
        self.services.notify.safe_push(
            conn, int(order["customer_id"]), "支付成功",
            f"订单 {order_no} 支付成功，等待商家接单。", order_no,
        )
        return {"result": "paid", "order_no": order_no, "status": str(new["status"])}

    def refund_of(self, conn: sqlite3.Connection, order_no: str) -> sqlite3.Row | None:
        """订单退款单，详情页展示用。"""
        order = repo.order_by_no(conn, order_no)
        if order is None:
            raise NotFound("订单不存在")
        return repo.refund_by_order(conn, int(order["id"]))

    def failed_refunds(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        """人工处理队列：退款失败的订单。"""
        return repo.refunds_of_status(conn, str(RefundStatus.FAILED))
