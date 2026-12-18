"""服务装配容器：把 12 个模块的服务、基础设施与事务边界装到一起。

表现层只认识这个容器，不直接碰数据库连接与仓储函数。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from application.account_service import AccountService
from application.address_service import AddressService
from application.admin_service import AdminService
from application.audit_service import AuditService
from application.cart_service import CartService
from application.catalog_service import CatalogService
from application.context import AppContext
from application.delivery_service import DeliveryService
from application.fulfillment_service import FulfillmentService
from application.notify_service import NotifyService
from application.order_service import OrderService
from application.payment_service import PaymentService
from application.shop_service import ShopService
from application.stats_service import StatsService
from config import Settings
from domain import order_machine
from infrastructure.clock import Clock
from infrastructure.db import Database
from infrastructure.payment_gateway import PaymentGateway
from infrastructure.seed import seed_demo_data


class Services:
    """应用服务容器。"""

    def __init__(self, db: Database, settings: Settings, clock: Clock | None = None,
                 gateway: PaymentGateway | None = None) -> None:
        order_machine.ensure_state_machine_valid()
        self.db = db
        self.settings = settings
        self.ctx = AppContext.build(settings, clock, gateway)
        self.audit = AuditService(self.ctx)
        self.notify = NotifyService(self.ctx)
        self.account = AccountService(self.ctx)
        self.shop = ShopService(self.ctx)
        self.catalog = CatalogService(self.ctx)
        self.cart = CartService(self.ctx)
        self.address = AddressService(self.ctx)
        self.order = OrderService(self.ctx)
        self.payment = PaymentService(self.ctx)
        self.fulfillment = FulfillmentService(self.ctx)
        self.delivery = DeliveryService(self.ctx)
        self.stats = StatsService(self.ctx)
        self.admin = AdminService(self.ctx)
        for service in self._all():
            service.bind(self)

    def _all(self) -> list[Any]:
        """所有服务，绑定兄弟引用时使用。"""
        return [
            self.audit, self.notify, self.account, self.shop, self.catalog,
            self.cart, self.address, self.order, self.payment, self.fulfillment,
            self.delivery, self.stats, self.admin,
        ]

    @contextmanager
    def session(self, write: bool = True) -> Iterator[sqlite3.Connection]:
        """请求级事务。"""
        with self.db.session(write=write) as conn:
            yield conn

    def bootstrap(self, with_seed: bool = True) -> None:
        """建库、建表，并在空库时写入演示数据。"""
        self.db.init_schema()
        if with_seed:
            with self.session() as conn:
                seed_demo_data(conn, self.ctx)

    def run_jobs(self) -> dict[str, int]:
        """跑一遍定时任务：超时关单、接单超时、取餐超时、幂等键清理。"""
        with self.session() as conn:
            closed = self.order.close_unpaid_orders(conn)
            accept = self.fulfillment.scan_timeouts(conn)
            overdue = self.delivery.scan_overdue(conn)
            purged = self.ctx.idempotency.purge(conn, self.ctx.clock.now())
        return {
            "closed_unpaid": closed,
            "accept_reminded": accept["reminded"],
            "accept_cancelled": accept["cancelled"],
            "pick_overdue": overdue,
            "idempotency_purged": purged,
        }
