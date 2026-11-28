"""应用上下文：配置、时钟、支付渠道与幂等组件。

服务不直接读环境变量，也不自己 new 时钟，全部从上下文取，
这样测试可以注入 FixedClock 与"退款失败"的沙箱渠道。
"""

from __future__ import annotations

from dataclasses import dataclass

from config import Settings
from infrastructure.clock import Clock
from infrastructure.idempotency import IdempotencyStore
from infrastructure.payment_gateway import PaymentGateway, build_gateway


@dataclass
class AppContext:
    """一次运行期共享的依赖集合。"""

    settings: Settings
    clock: Clock
    gateway: PaymentGateway
    idempotency: IdempotencyStore

    @classmethod
    def build(cls, settings: Settings, clock: Clock | None = None,
              gateway: PaymentGateway | None = None) -> AppContext:
        """按配置装配默认依赖，测试可传入替代实现。"""
        return cls(
            settings=settings,
            clock=clock or Clock(),
            gateway=gateway or build_gateway(settings.pay_channel, settings.pay_secret),
            idempotency=IdempotencyStore(settings.idempotency_ttl_seconds),
        )
