"""服务基类：统一持有上下文与兄弟服务的引用。

跨模块协作（下单要扣库存、出餐要建配送单、取消要发起退款）通过
self.services.xxx 调用对方的应用服务接口，而不是互相 import 具体实现。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查
    from application.container import Services
    from application.context import AppContext


class BaseService:
    """所有应用服务的父类。"""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.services: Services | None = None

    def bind(self, services: Services) -> None:
        """由容器在装配完成后回填兄弟服务引用。"""
        self.services = services

    @property
    def settings(self):
        """快捷访问配置。"""
        return self.ctx.settings

    @property
    def clock(self):
        """快捷访问时钟。"""
        return self.ctx.clock
