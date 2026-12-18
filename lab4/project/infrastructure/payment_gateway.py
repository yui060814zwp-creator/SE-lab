"""支付渠道适配（REQ-024）。

对外只暴露三个动作：下单、验回调签名、退款。沙箱与正式渠道实现同一端口，
业务代码（PaymentService）不关心是哪一个，切换只改配置里的 pay_channel。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass

from domain.errors import PaymentError


@dataclass(frozen=True)
class PaymentIntent:
    """一次"拉起支付"的结果。"""

    channel: str
    order_no: str
    txn_no: str
    amount_cents: int
    signature: str


@dataclass(frozen=True)
class RefundReceipt:
    """退款回执。"""

    success: bool
    receipt_no: str
    fail_reason: str = ""


class PaymentGateway(ABC):
    """支付渠道端口：业务层只依赖这三个方法。"""

    name = "base"

    @abstractmethod
    def create_payment(self, order_no: str, amount_cents: int) -> PaymentIntent:
        """创建支付单并返回带签名的支付意图。"""

    @abstractmethod
    def sign(self, order_no: str, txn_no: str, amount_cents: int) -> str:
        """对回调要素签名，供渠道回调与自测使用。"""

    @abstractmethod
    def verify_callback(self, order_no: str, txn_no: str, amount_cents: int,
                        signature: str) -> None:
        """校验回调签名，失败抛 PaymentError。"""

    @abstractmethod
    def refund(self, order_no: str, txn_no: str, amount_cents: int) -> RefundReceipt:
        """发起全额退款。"""


class SandboxGateway(PaymentGateway):
    """沙箱渠道：用 HMAC-SHA256 模拟验签，可选注入退款失败以演示人工队列。"""

    name = "sandbox"

    def __init__(self, secret: str, fail_refund: bool = False) -> None:
        self._secret = secret.encode("utf-8")
        self._fail_refund = fail_refund
        self.refund_calls: list[tuple[str, int]] = []

    def _digest(self, order_no: str, txn_no: str, amount_cents: int) -> str:
        """要素拼接后做 HMAC。"""
        message = f"{self.name}|{order_no}|{txn_no}|{amount_cents}".encode("utf-8")
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()

    def create_payment(self, order_no: str, amount_cents: int) -> PaymentIntent:
        """生成渠道交易号与签名。"""
        txn_no = f"SBX{secrets.randbelow(10 ** 10):010d}"
        return PaymentIntent(
            channel=self.name,
            order_no=order_no,
            txn_no=txn_no,
            amount_cents=amount_cents,
            signature=self._digest(order_no, txn_no, amount_cents),
        )

    def sign(self, order_no: str, txn_no: str, amount_cents: int) -> str:
        """对外暴露签名能力，便于客户端发起沙箱支付。"""
        return self._digest(order_no, txn_no, amount_cents)

    def verify_callback(self, order_no: str, txn_no: str, amount_cents: int,
                        signature: str) -> None:
        """验签：不一致一律拒绝，不改任何状态。"""
        expected = self._digest(order_no, txn_no, amount_cents)
        if not signature or not hmac.compare_digest(expected, signature):
            raise PaymentError("支付回调验签失败")

    def refund(self, order_no: str, txn_no: str, amount_cents: int) -> RefundReceipt:
        """退款：默认成功，可配置失败以便演示"退款失败进人工队列"。"""
        self.refund_calls.append((order_no, amount_cents))
        if self._fail_refund:
            return RefundReceipt(False, f"RF{secrets.randbelow(10 ** 8):08d}", "渠道返回余额不足")
        return RefundReceipt(True, f"RF{secrets.randbelow(10 ** 8):08d}")


class WechatPayGateway(SandboxGateway):
    """正式渠道占位实现：接口一致，仅渠道名不同。

    真实接入时需要换成证书、平台验签与退款 API，但订单、退款与状态机代码不变，
    这是 REQ-024"切换通道只改配置"的验证方式。
    """

    name = "wechat"


def build_gateway(channel: str, secret: str, fail_refund: bool = False) -> PaymentGateway:
    """按配置装配渠道实现。"""
    if channel == "wechat":
        return WechatPayGateway(secret, fail_refund=fail_refund)
    return SandboxGateway(secret, fail_refund=fail_refund)
