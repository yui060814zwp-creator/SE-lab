"""M3 菜品、规格与库存：建档、上下架、改价、售罄与四项组合查询。

四条业务规则直接对应 REQ-004、REQ-005：
1. 价格挂在规格上，菜品展示价为最低价；
2. 有历史订单的菜品只允许下架，不提供物理删除；
3. 价格必须大于 0 且不超过 9999 元，同菜规格名不重复；
4. 查询条件之间是"与"，每页 20 条，价格区间传反了自动交换。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from application.base import BaseService
from domain.enums import LogType, Role
from domain.errors import Forbidden, NotFound, ValidationError
from domain.models import Account
from domain.money import parse_price
from infrastructure import repositories as repo


class CatalogService(BaseService):
    """菜品与规格服务。"""

    def _owned_shop_id(self, conn: sqlite3.Connection, account: Account,
                       shop_id: int) -> None:
        """校验店铺归属，越权时记一条拒绝日志。"""
        if account.role != Role.MERCHANT:
            self.services.audit.record_denied(
                conn, account, action="catalog_write", target_no=str(shop_id)
            )
            raise Forbidden("只有商家可以维护菜品")
        if repo.shop_by_merchant(conn, account.id, shop_id) is None:
            self.services.audit.record_denied(
                conn, account, action="catalog_write", target_no=str(shop_id)
            )
            raise Forbidden("无权维护其他店铺的菜品")

    def _dish_of_merchant(self, conn: sqlite3.Connection, account: Account,
                          dish_id: int) -> sqlite3.Row:
        """按菜品取所属店铺并校验归属。"""
        dish = repo.dish_by_id(conn, dish_id)
        if dish is None:
            raise NotFound("菜品不存在")
        self._owned_shop_id(conn, account, int(dish["shop_id"]))
        return dish

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def menu(self, conn: sqlite3.Connection, shop_id: int, *, keyword: str = "",
             category_id: int | None = None, price_min: int | None = None,
             price_max: int | None = None, in_stock: bool = False,
             include_unlisted: bool = False, page: int = 1) -> dict[str, Any]:
        """按四项条件组合查询，按分类分组返回。"""
        if price_min is not None and price_max is not None and price_min > price_max:
            price_min, price_max = price_max, price_min
        page = max(1, int(page))
        limit = self.settings.page_size
        rows = repo.dishes_of_shop(
            conn, shop_id, listed_only=not include_unlisted, category_id=category_id,
            keyword=keyword.strip(), price_min=price_min, price_max=price_max,
            in_stock=in_stock, limit=limit, offset=(page - 1) * limit,
        )
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            item = dict(row)
            # 一页最多 20 道菜，逐道取规格比一条大 JOIN 更容易读，且查询次数有上界
            item["specs"] = [dict(spec) for spec in repo.specs_of_dish(conn, int(row["id"]))]
            groups.setdefault(str(row["category_name"]), []).append(item)
        total = repo.count_dishes(conn, shop_id)
        return {
            "groups": groups,
            "page": page,
            "page_size": limit,
            "has_next": len(rows) == limit,
            "total_dishes": total,
            "categories": repo.categories_of_shop(conn, shop_id),
        }

    def dish_detail(self, conn: sqlite3.Connection, dish_id: int) -> dict[str, Any]:
        """菜品与其规格，顾客选规格时使用。"""
        dish = repo.dish_by_id(conn, dish_id)
        if dish is None:
            raise NotFound("菜品不存在")
        return {"dish": dish, "specs": repo.specs_of_dish(conn, dish_id)}

    # ------------------------------------------------------------------
    # 维护
    # ------------------------------------------------------------------
    def create_dish(self, conn: sqlite3.Connection, account: Account, shop_id: int, *,
                    name: str, category_id: int, intro: str = "",
                    specs: list[dict[str, Any]] | None = None) -> int:
        """新建菜品：默认未上架，至少一个规格，价格为规格价。"""
        self._owned_shop_id(conn, account, shop_id)
        if not name.strip():
            raise ValidationError("菜品名称不能为空")
        categories = {int(row["id"]) for row in repo.categories_of_shop(conn, shop_id)}
        if int(category_id) not in categories:
            raise ValidationError("菜品分类不属于当前店铺")
        prepared = self._prepare_specs(specs or [{"name": "标准份", "price": "18.00",
                                                  "stock": 50}])
        dish_id = repo.insert(
            conn, "dishes",
            {
                "shop_id": shop_id,
                "category_id": int(category_id),
                "name": name.strip()[:30],
                "intro": intro.strip()[:120],
                "image": "",
                "listed": 0,
                "created_at": self.clock.now().isoformat(timespec="seconds"),
            },
        )
        for item in prepared:
            repo.insert(conn, "specs", {"dish_id": dish_id, **item})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.PRICE_CHANGE, target_type="dish", target_no=str(dish_id),
            after={"name": name.strip(), "specs": len(prepared)},
        )
        return dish_id

    def _prepare_specs(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """校验规格：名称不重复、价格合法、库存非负。"""
        if not specs:
            raise ValidationError("至少需要一个规格")
        names: set[str] = set()
        prepared: list[dict[str, Any]] = []
        for spec in specs:
            name = str(spec.get("name", "")).strip()
            if not name:
                raise ValidationError("规格名称不能为空")
            if name in names:
                raise ValidationError(f"规格名称重复：{name}")
            names.add(name)
            price = parse_price(str(spec.get("price", "")))
            try:
                stock = int(spec.get("stock", 0))
            except (TypeError, ValueError) as exc:
                raise ValidationError("库存必须是整数") from exc
            if stock < 0:
                raise ValidationError("库存不能为负数")
            prepared.append({
                "name": name[:20],
                "price_cents": price,
                "stock": stock,
                "sold_out": 1 if spec.get("sold_out") else 0,
            })
        return prepared

    def update_dish(self, conn: sqlite3.Connection, account: Account, dish_id: int, *,
                    name: str, intro: str, category_id: int) -> None:
        """改基础信息，不影响已支付订单中的价格快照（REQ-004 异常情况 4）。"""
        dish = self._dish_of_merchant(conn, account, dish_id)
        if not name.strip():
            raise ValidationError("菜品名称不能为空")
        category_ids = {
            int(row["id"]) for row in repo.categories_of_shop(conn, int(dish["shop_id"]))
        }
        if int(category_id) not in category_ids:
            raise ValidationError("菜品分类不属于当前店铺")
        repo.update(conn, "dishes", dish_id, {
            "name": name.strip()[:30],
            "intro": intro.strip()[:120],
            "category_id": int(category_id),
        })
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.PRICE_CHANGE, target_type="dish", target_no=str(dish_id),
            before={"name": dish["name"]}, after={"name": name.strip()},
        )

    def set_listed(self, conn: sqlite3.Connection, account: Account, dish_id: int,
                   listed: bool, ip: str = "") -> str:
        """上架／下架，写上下架日志。"""
        dish = self._dish_of_merchant(conn, account, dish_id)
        repo.update(conn, "dishes", dish_id, {"listed": 1 if listed else 0})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.LIST_TOGGLE, target_type="dish", target_no=str(dish_id),
            before={"listed": int(dish["listed"])}, after={"listed": int(bool(listed))},
            ip=ip,
        )
        return "已上架" if listed else "已下架"

    def delete_dish(self, conn: sqlite3.Connection, account: Account, dish_id: int,
                    ip: str = "") -> str:
        """删除：被历史订单引用时转为下架并说明原因。"""
        dish = self._dish_of_merchant(conn, account, dish_id)
        if repo.dish_referenced(conn, dish_id):
            repo.update(conn, "dishes", dish_id, {"listed": 0})
            self.services.audit.record(
                conn, actor_id=account.id, actor_role=account.role,
                log_type=LogType.LIST_TOGGLE, target_type="dish", target_no=str(dish_id),
                before={"listed": int(dish["listed"]), "deleted": False},
                after={"listed": 0, "deleted": False},
                ip=ip,
            )
            return "该菜品存在历史订单，已转为下架"
        # 购物车通过外键引用规格；删菜前先清理引用它的购物车行，避免外键冲突
        conn.execute("DELETE FROM cart_items WHERE dish_id = ?", (dish_id,))
        conn.execute("DELETE FROM specs WHERE dish_id = ?", (dish_id,))
        conn.execute("DELETE FROM dishes WHERE id = ?", (dish_id,))
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.LIST_TOGGLE, target_type="dish", target_no=str(dish_id),
            after={"deleted": True}, ip=ip,
        )
        return "已删除"

    def add_spec(self, conn: sqlite3.Connection, account: Account, dish_id: int, *,
                 name: str, price: str, stock: int) -> int:
        """新增规格。"""
        self._dish_of_merchant(conn, account, dish_id)
        prepared = self._prepare_specs([{"name": name, "price": price, "stock": stock}])[0]
        if repo.spec_duplicate(conn, dish_id, prepared["name"]):
            raise ValidationError(f"规格名称重复：{prepared['name']}")
        spec_id = repo.insert(conn, "specs", {"dish_id": dish_id, **prepared})
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role,
            log_type=LogType.PRICE_CHANGE, target_type="spec", target_no=str(spec_id),
            after={"name": prepared["name"], "price": prepared["price_cents"]},
        )
        return spec_id

    def save_spec(self, conn: sqlite3.Connection, account: Account, spec_id: int, *,
                  price: str | None = None, stock: int | None = None,
                  sold_out: bool | None = None, ip: str = "") -> None:
        """改价、改库存、设置售罄；改价与售罄分别记日志。"""
        row = repo.spec_by_id(conn, spec_id)
        if row is None:
            raise NotFound("规格不存在")
        self._dish_of_merchant(conn, account, int(row["dish_id"]))
        values: dict[str, Any] = {}
        before: dict[str, Any] = {}
        log_type = ""
        if price is not None:
            cents = parse_price(price)
            if cents != int(row["price_cents"]):
                values["price_cents"] = cents
                before["price_cents"] = int(row["price_cents"])
                log_type = LogType.PRICE_CHANGE
        if stock is not None:
            if int(stock) < 0:
                raise ValidationError("库存不能为负数")
            values["stock"] = int(stock)
            if int(stock) != int(row["stock"]):
                # 库存调整属于"可售性设置"，归入 17 类中的售罄设置，避免出现空类型日志
                log_type = log_type or LogType.SOLD_OUT
        if sold_out is not None:
            values["sold_out"] = 1 if sold_out else 0
            before["sold_out"] = int(row["sold_out"])
            log_type = log_type or LogType.SOLD_OUT
        if not values:
            return
        if not log_type:  # 只改库存且值未变时不会有写入，这里兜底
            log_type = LogType.SOLD_OUT
        repo.update(conn, "specs", spec_id, values)
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=log_type,
            target_type="spec", target_no=str(spec_id), before=before, after=values, ip=ip,
        )
