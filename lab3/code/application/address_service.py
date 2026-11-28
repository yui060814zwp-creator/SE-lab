"""M8 收货地址与配送范围校验（REQ-020）。

四条规则：
1. 最多 10 条，默认地址唯一；
2. 手机号必须为 11 位大陆手机号；
3. 楼栋门牌缺失允许保存，但下单前提示补充；
4. 距离由后端按店铺坐标计算，超出配送半径时拒绝下单并给出自取路径。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import Role
from domain.errors import Forbidden, NotFound, ValidationError
from domain.geo import distance_km
from domain.models import Account, Address, Shop
from infrastructure import repositories as repo
from infrastructure.clock import to_db
from infrastructure.security import validate_phone


class AddressService(BaseService):
    """收货地址服务。"""

    def _require_customer(self, account: Account) -> None:
        """地址只属于顾客。"""
        if account.role != Role.CUSTOMER:
            raise Forbidden("只有顾客可以维护收货地址")

    def list_of(self, conn: sqlite3.Connection, account: Account,
                shop: Shop | None = None) -> list[dict[str, Any]]:
        """地址列表；给定店铺时附带距离与是否超范围。"""
        self._require_customer(account)
        result: list[dict[str, Any]] = []
        for row in repo.addresses_of(conn, account.id):
            address = dict(row)
            if shop is not None:
                distance = distance_km(shop.lat, shop.lng, row["lat"], row["lng"])
                address["distance_km"] = distance
                address["out_of_range"] = distance > shop.radius_km
            address["detail_incomplete"] = not any(ch.isdigit() for ch in row["detail"])
            result.append(address)
        return result

    def create(self, conn: sqlite3.Connection, account: Account, *, contact: str,
               phone: str, detail: str, is_default: bool = False,
               lat: float | None = None, lng: float | None = None) -> int:
        """新增地址：上限 10 条，手机号校验，默认地址唯一。"""
        self._require_customer(account)
        if repo.address_count(conn, account.id) >= self.settings.max_addresses:
            raise ValidationError(
                f"最多保存 {self.settings.max_addresses} 个收货地址，请先删除不用的地址"
            )
        if not contact.strip():
            raise ValidationError("联系人不能为空")
        phone = validate_phone(phone)
        if not detail.strip():
            raise ValidationError("地址详情不能为空")
        shop_row = repo.shops_all(conn)[0] if repo.shops_all(conn) else None
        if shop_row is None:
            raise NotFound("平台尚未创建店铺")
        point_lat = float(lat) if lat is not None else float(shop_row["lat"])
        point_lng = float(lng) if lng is not None else float(shop_row["lng"]) + 0.01
        distance = distance_km(float(shop_row["lat"]), float(shop_row["lng"]),
                               point_lat, point_lng)
        if is_default or repo.address_count(conn, account.id) == 0:
            conn.execute("UPDATE addresses SET is_default = 0 WHERE customer_id = ?",
                         (account.id,))
            is_default = True
        address_id = repo.insert(
            conn, "addresses",
            {
                "customer_id": account.id,
                "contact": contact.strip()[:20],
                "phone": phone,
                "detail": detail.strip()[:120],
                "is_default": 1 if is_default else 0,
                "lat": point_lat,
                "lng": point_lng,
                "distance_km": distance,
                "created_at": to_db(self.clock.now()),
            },
        )
        return address_id

    def set_default(self, conn: sqlite3.Connection, account: Account,
                    address_id: int) -> None:
        """切换默认地址，原默认自动取消。"""
        self._require_customer(account)
        if repo.address_by_id(conn, address_id, account.id) is None:
            raise NotFound("地址不存在")
        conn.execute("UPDATE addresses SET is_default = 0 WHERE customer_id = ?",
                     (account.id,))
        conn.execute("UPDATE addresses SET is_default = 1 WHERE id = ?", (address_id,))

    def delete(self, conn: sqlite3.Connection, account: Account, address_id: int) -> None:
        """删除地址；删掉默认地址后把最新一条设为默认。"""
        self._require_customer(account)
        row = repo.address_by_id(conn, address_id, account.id)
        if row is None:
            raise NotFound("地址不存在")
        conn.execute("DELETE FROM addresses WHERE id = ?", (address_id,))
        if int(row["is_default"]):
            remain = repo.addresses_of(conn, account.id)
            if remain:
                conn.execute("UPDATE addresses SET is_default = 1 WHERE id = ?",
                             (int(remain[0]["id"]),))

    def get(self, conn: sqlite3.Connection, account: Account, address_id: int) -> Address:
        """按归属取地址。"""
        self._require_customer(account)
        row = repo.address_by_id(conn, address_id, account.id)
        if row is None:
            raise NotFound("地址不存在")
        return Address.from_row(row)

    def default_of(self, conn: sqlite3.Connection, account: Account) -> Address | None:
        """默认地址，没有则为第一条。"""
        rows = repo.addresses_of(conn, account.id)
        if not rows:
            return None
        return Address.from_row(rows[0])

    def check_delivery(self, address: Address, shop: Shop) -> dict[str, Any]:
        """配送范围校验结果，供确认订单页与下单接口共用。"""
        distance = distance_km(shop.lat, shop.lng, address.lat, address.lng)
        out_of_range = distance > shop.radius_km
        incomplete = not any(ch.isdigit() for ch in address.detail)
        return {
            "distance_km": distance,
            "radius_km": shop.radius_km,
            "out_of_range": out_of_range,
            "detail_incomplete": incomplete,
            "message": (
                f"距店铺 {distance:.1f} km，超出配送范围（{shop.radius_km:.1f} km），可选择到店自取"
                if out_of_range
                else f"距店铺 {distance:.1f} km，在配送范围（{shop.radius_km:.1f} km）内"
            ),
        }
