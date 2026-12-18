"""M2 店铺与营业状态：三态切换、营业时间校验与"能否下单"判定。

REQ-003 的两个易错点在这里处理：
1. 营业状态挂在店铺上而不是商家上（一家商家可有多家店，互不联动）；
2. 状态为休息中／暂停接单时仍可浏览，只是"能否下单"为否并给出原因。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from application.base import BaseService
from domain.enums import SHOP_STATUS_LABELS, ShopStatus
from domain.errors import Forbidden, NotFound, ValidationError
from domain.models import Account, Shop
from infrastructure import repositories as repo
from infrastructure.clock import TZ_CN

TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class ShopService(BaseService):
    """店铺服务。"""

    def shops_of(self, conn: sqlite3.Connection, account: Account) -> list[sqlite3.Row]:
        """商家自己的店铺；其他角色返回空列表。"""
        if account.role != "merchant":
            return []
        return repo.shops_of_merchant(conn, account.id)

    def resolve(self, conn: sqlite3.Connection, account: Account,
                shop_id: int | None = None) -> Shop:
        """取商家自己的店铺，用于所有商家端操作前的归属校验。"""
        if account.role != "merchant":
            raise Forbidden("只有商家可以操作店铺")
        shops = repo.shops_of_merchant(conn, account.id)
        if not shops:
            raise NotFound("当前账号未绑定店铺")
        if shop_id is None:
            return Shop.from_row(shops[0])
        for row in shops:
            if int(row["id"]) == int(shop_id):
                return Shop.from_row(row)
        raise Forbidden("无权操作其他商家的店铺")

    def public_shop(self, conn: sqlite3.Connection, shop_id: int) -> Shop:
        """顾客端只读店铺信息。"""
        row = repo.shop_by_id(conn, shop_id)
        if row is None:
            raise NotFound("店铺不存在")
        return Shop.from_row(row)

    def set_status(self, conn: sqlite3.Connection, account: Account, shop_id: int,
                   status: str) -> Shop:
        """切换营业中／休息中／暂停接单。"""
        shop = self.resolve(conn, account, shop_id)
        if str(status) not in {str(item) for item in ShopStatus}:
            raise ValidationError("营业状态只能是营业中、休息中或暂停接单")
        repo.update(conn, "shops", shop.id, {"status": str(status)})
        return Shop.from_row(repo.shop_by_id(conn, shop.id))

    def set_forced_open(self, conn: sqlite3.Connection, account: Account, shop_id: int,
                        forced: bool) -> Shop:
        """非营业时间临时开启接单（REQ-003 正常结果）。"""
        shop = self.resolve(conn, account, shop_id)
        repo.update(conn, "shops", shop.id, {"forced_open": 1 if forced else 0})
        return Shop.from_row(repo.shop_by_id(conn, shop.id))

    def update_info(self, conn: sqlite3.Connection, account: Account, shop_id: int,
                    *, name: str, address: str, phone: str, open_time: str,
                    close_time: str) -> Shop:
        """保存店铺资料；营业时间不合法时报具体字段（REQ-003 异常情况 1）。"""
        shop = self.resolve(conn, account, shop_id)
        errors: dict[str, str] = {}
        if not name.strip():
            errors["name"] = "店铺名称不能为空"
        if not address.strip():
            errors["address"] = "店铺地址不能为空"
        if not re.match(r"^1[3-9]\d{9}$", phone.strip()):
            errors["phone"] = "联系电话应为 11 位大陆手机号"
        if not TIME_PATTERN.match(open_time.strip()):
            errors["open_time"] = "开始时间格式应为 HH:MM"
        if not TIME_PATTERN.match(close_time.strip()):
            errors["close_time"] = "结束时间格式应为 HH:MM"
        if not errors and open_time.strip() >= close_time.strip():
            errors["close_time"] = "结束时间必须晚于开始时间；跨天营业请拆分营业时段"
        if errors:
            raise ValidationError("店铺资料有 " + str(len(errors)) + " 处需要修改",
                                  detail=errors)
        repo.update(
            conn, "shops", shop.id,
            {
                "name": name.strip(),
                "address": address.strip(),
                "phone": phone.strip(),
                "open_time": open_time.strip(),
                "close_time": close_time.strip(),
            },
        )
        return Shop.from_row(repo.shop_by_id(conn, shop.id))

    def can_order(self, shop: Shop) -> tuple[bool, str]:
        """营业状态与营业时间共同决定能否下单。"""
        if shop.status != ShopStatus.OPEN:
            return False, f"店铺{SHOP_STATUS_LABELS[str(shop.status)]}，暂不接单"
        if shop.forced_open:
            return True, "已临时开启接单"
        now = self.clock.now().astimezone(TZ_CN).time()
        start = datetime.strptime(shop.open_time, "%H:%M").time()
        end = datetime.strptime(shop.close_time, "%H:%M").time()
        if start <= now <= end:
            return True, "营业中"
        return False, f"不在营业时间（{shop.open_time}–{shop.close_time}），暂不接单"

    def assert_can_order(self, shop: Shop) -> None:
        """不能下单时抛出冲突，把原因带回界面。"""
        allowed, reason = self.can_order(shop)
        if not allowed:
            raise ValidationError(reason)

    def stats_shops(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        """平台视角的店铺列表（管理员）。"""
        return repo.shops_all(conn)
