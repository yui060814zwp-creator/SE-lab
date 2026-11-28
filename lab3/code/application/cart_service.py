"""M4 购物车：同店约束、改价比对、售罄置灰与数量上限。

REQ-006 的四个异常都在这里处理：
1. 改价后结算页提示"已由 X 元变为 Y 元"；
2. 售罄或下架行不可选中；
3. 数量为 0 移除，单行上限 99；
4. 购物车只保留同店商品。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import Role
from domain.errors import Conflict, Forbidden, NotFound, ValidationError
from domain.models import Account
from domain.money import MAX_QTY, parse_qty
from infrastructure import repositories as repo


class CartService(BaseService):
    """购物车服务。"""

    def _require_customer(self, account: Account) -> None:
        """购物车只属于顾客。"""
        if account.role != Role.CUSTOMER:
            raise Forbidden("只有顾客可以使用购物车")

    def add(self, conn: sqlite3.Connection, account: Account, spec_id: int,
            qty: int = 1) -> None:
        """加购：按"用户 + 规格"唯一，数量累加，校验同店约束。"""
        self._require_customer(account)
        spec = repo.spec_by_id(conn, spec_id)
        if spec is None:
            raise NotFound("规格不存在")
        dish = repo.dish_by_id(conn, int(spec["dish_id"]))
        if dish is None:
            raise NotFound("菜品不存在")
        if not dish["listed"]:
            raise ValidationError("该菜品已下架")
        if int(spec["sold_out"]) or int(spec["stock"]) <= 0:
            raise ValidationError("该规格已售罄")
        cart_shop = repo.cart_shop(conn, account.id)
        if cart_shop is not None and int(cart_shop["id"]) != int(dish["shop_id"]):
            raise Conflict("购物车只保留同一店铺的商品，请先结算或清空当前店铺的商品")
        existing = repo.cart_row(conn, account.id, spec_id)
        want = max(1, int(qty))
        if existing is not None:
            total = int(existing["qty"]) + want
            if total > MAX_QTY:
                raise ValidationError(f"单行数量不能超过 {MAX_QTY} 份")
            repo.update(conn, "cart_items", int(existing["id"]), {"qty": total})
            return
        repo.insert(
            conn, "cart_items",
            {
                "customer_id": account.id,
                "shop_id": int(dish["shop_id"]),
                "dish_id": int(dish["id"]),
                "spec_id": spec_id,
                "qty": want,
                "price_cents_at_add": int(spec["price_cents"]),
                "created_at": self.clock.now().isoformat(timespec="seconds"),
            },
        )

    def update_qty(self, conn: sqlite3.Connection, account: Account, item_id: int,
                   qty: int | str) -> str:
        """改数量：0 表示移除，超过 99 报错。"""
        self._require_customer(account)
        item = repo.one(
            conn, "SELECT * FROM cart_items WHERE id = ? AND customer_id = ?",
            (item_id, account.id),
        )
        if item is None:
            raise NotFound("购物车中没有该商品")
        value = parse_qty(qty)
        if value == 0:
            conn.execute("DELETE FROM cart_items WHERE id = ?", (item_id,))
            return "removed"
        repo.update(conn, "cart_items", item_id, {"qty": value})
        return "updated"

    def remove(self, conn: sqlite3.Connection, account: Account, item_id: int) -> None:
        """删除一行。"""
        self._require_customer(account)
        conn.execute(
            "DELETE FROM cart_items WHERE id = ? AND customer_id = ?", (item_id, account.id)
        )

    def clear(self, conn: sqlite3.Connection, account: Account) -> None:
        """清空购物车。"""
        self._require_customer(account)
        conn.execute("DELETE FROM cart_items WHERE customer_id = ?", (account.id,))

    def view(self, conn: sqlite3.Connection, account: Account) -> dict[str, Any]:
        """购物车视图：标出改价与不可售行，合计只算可售商品。"""
        self._require_customer(account)
        rows = repo.cart_of(conn, account.id)
        items: list[dict[str, Any]] = []
        subtotal = 0
        price_changed: list[dict[str, Any]] = []
        unavailable = 0
        for row in rows:
            item = dict(row)
            item["price_changed"] = int(row["price_cents_at_add"]) != int(row["price_cents"])
            reason = ""
            if not row["listed"]:
                reason = "已下架"
            elif int(row["sold_out"]):
                reason = "已售罄"
            elif int(row["stock"]) <= 0:
                reason = "已售罄"
            elif int(row["stock"]) < int(row["qty"]):
                reason = f"库存不足（剩 {row['stock']} 份）"
            item["unavailable_reason"] = reason
            item["available"] = not reason
            item["amount_yuan"] = f"{int(row['amount_cents']) / 100:.2f}"
            item["price_yuan"] = f"{int(row['price_cents']) / 100:.2f}"
            item["old_price_yuan"] = f"{int(row['price_cents_at_add']) / 100:.2f}"
            if item["price_changed"]:
                price_changed.append(item)
            if reason:
                unavailable += 1
            else:
                subtotal += int(row["amount_cents"])
            items.append(item)
        shop = repo.cart_shop(conn, account.id)
        delivery_fee = self.settings.delivery_fee_cents if shop else 0
        return {
            "shop": shop,
            "items": items,
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "total": subtotal + (delivery_fee if items else 0),
            "price_changed": price_changed,
            "unavailable": unavailable,
            "count": sum(int(item["qty"]) for item in items),
        }
