"""菜品、购物车与收货地址测试：四项组合查询、下架代替删除、同店约束、数量与价格边界。

这些规则对应 REQ-004/005/006/020，异常路径比正常路径更重要，
所以每个用例都同时断言"操作被拒"与"数据没有被改坏"。
"""

from __future__ import annotations

import pytest

from domain.enums import OrderStatus
from domain.errors import Conflict, NotFound, ValidationError
from domain.models import Shop
from infrastructure import repositories as repo


def _names(result: dict) -> list[str]:
    """把按分类分组的菜单结果摊平成菜名列表。"""
    return [item["name"] for items in result["groups"].values() for item in items]


def test_menu_combines_four_filters_with_and(env) -> None:
    """关键词、分类、价格区间、有货四项之间是"与"关系（REQ-005）。"""
    with env.session(write=False) as conn:
        main = env.category_id("主食")
        drink = env.category_id("饮品")
        keyword = env.services.catalog.menu(conn, env.shop_id, keyword="饭")
        by_category = env.services.catalog.menu(conn, env.shop_id, category_id=main)
        by_price = env.services.catalog.menu(conn, env.shop_id,
                                             price_min=1000, price_max=1600)
        combined = env.services.catalog.menu(
            conn, env.shop_id, keyword="饭", category_id=main,
            price_min=1700, price_max=1800, in_stock=True,
        )
        empty = env.services.catalog.menu(conn, env.shop_id, keyword="饭",
                                          category_id=drink)

    assert _names(keyword) == ["梅菜肉饼饭", "卤肉饭"]
    assert _names(by_category) == ["梅菜肉饼饭", "卤肉饭"]
    assert _names(by_price) == ["卤肉饭", "手工水饺", "炸鸡柳"]   # 16.00 / 12.00 / 10.00
    assert _names(combined) == ["梅菜肉饼饭"]
    assert empty["groups"] == {}
    assert keyword["has_next"] is False
    assert keyword["total_dishes"] == 6
    assert keyword["page_size"] == env.settings.page_size


def test_menu_swaps_reversed_price_range(env) -> None:
    """价格区间传反（最小值 > 最大值）时自动交换，而不是返回空菜单。"""
    with env.session(write=False) as conn:
        normal = env.services.catalog.menu(conn, env.shop_id,
                                           price_min=1000, price_max=1600)
        reversed_range = env.services.catalog.menu(conn, env.shop_id,
                                                   price_min=1600, price_max=1000)
    assert _names(reversed_range) == _names(normal) == ["卤肉饭", "手工水饺", "炸鸡柳"]


def test_menu_price_filter_uses_lowest_spec_price(env) -> None:
    """价格筛选按菜品最低规格价判定，菜品展示价即最低价。"""
    with env.session(write=False) as conn:
        exact = env.services.catalog.menu(conn, env.shop_id,
                                         price_min=1800, price_max=1800)
        detail = env.services.catalog.dish_detail(conn, env.dish_id("梅菜肉饼饭"))
    assert _names(exact) == ["梅菜肉饼饭"]
    assert int(detail["dish"]["id"]) == env.dish_id("梅菜肉饼饭")
    prices = sorted(int(spec["price_cents"]) for spec in detail["specs"])
    assert prices == [1800, 2200]


def test_menu_in_stock_excludes_sold_out_dish(env) -> None:
    """设置售罄后，"仅看有货"条件必须把该菜品过滤掉。"""
    soy = env.spec_id("现磨豆浆", "中杯")
    with env.session() as conn:
        env.services.catalog.save_spec(conn, env.merchant, soy, sold_out=True)
        in_stock = env.services.catalog.menu(conn, env.shop_id, in_stock=True)
        all_dishes = env.services.catalog.menu(conn, env.shop_id)
    assert "现磨豆浆" not in _names(in_stock)
    assert "现磨豆浆" in _names(all_dishes)
    assert len(_names(in_stock)) == 5


def test_delete_dish_with_history_turns_into_unlisted(env) -> None:
    """被历史订单引用的菜品不能物理删除，只能转下架并说明原因。"""
    order_no = env.paid_order(spec=("梅菜肉饼饭", "小份"))
    dish = env.dish_id("梅菜肉饼饭")
    assert env.order_row(order_no)["status"] == str(OrderStatus.PENDING_ACCEPT)

    with env.session() as conn:
        message = env.services.catalog.delete_dish(conn, env.merchant, dish)
    assert message == "该菜品存在历史订单，已转为下架"
    with env.session(write=False) as conn:
        row = repo.dish_by_id(conn, dish)
        specs = repo.specs_of_dish(conn, dish)
    assert row is not None
    assert int(row["listed"]) == 0
    assert len(specs) == 2
    logs = env.logs(target_no=str(dish), log_type="list_toggle")
    assert len(logs) == 1
    assert "deleted" in logs[0]["before_json"]


def test_delete_dish_without_history_removes_row_and_specs(env) -> None:
    """没有历史订单的菜品可以真删除，规格一并清掉。"""
    with env.session() as conn:
        dish_id = env.services.catalog.create_dish(
            conn, env.merchant, env.shop_id, name="临时新品",
            category_id=env.category_id("小吃"),
            specs=[{"name": "标准份", "price": "9.90", "stock": 5}],
        )
    with env.session(write=False) as conn:
        assert repo.dish_by_id(conn, dish_id) is not None
        assert len(repo.specs_of_dish(conn, dish_id)) == 1

    with env.session() as conn:
        assert env.services.catalog.delete_dish(conn, env.merchant, dish_id) == "已删除"
    with env.session(write=False) as conn:
        assert repo.dish_by_id(conn, dish_id) is None
        assert not repo.specs_of_dish(conn, dish_id)


def test_spec_price_and_stock_boundaries(env) -> None:
    """规格价格必须 >0 且 ≤9999 元，名称不重复、库存非负。"""
    dish = env.dish_id("梅菜肉饼饭")
    for price in ("0", "-1.00", "9999.01", "abc"):
        with pytest.raises(ValidationError):
            with env.session() as conn:
                env.services.catalog.add_spec(conn, env.merchant, dish,
                                              name="超大份", price=price, stock=5)

    with env.session() as conn:
        spec_id = env.services.catalog.add_spec(conn, env.merchant, dish,
                                                name="超大份", price="9999.00", stock=5)
    with env.session(write=False) as conn:
        assert int(repo.spec_by_id(conn, spec_id)["price_cents"]) == 999_900

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.catalog.add_spec(conn, env.merchant, dish,
                                          name="超大份", price="10.00", stock=5)
    assert "规格名称重复" in err.value.message

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.catalog.add_spec(conn, env.merchant, dish,
                                          name="微辣份", price="10.00", stock=-1)
    assert "库存不能为负数" in err.value.message

    with pytest.raises(ValidationError):
        with env.session() as conn:
            env.services.catalog.save_spec(conn, env.merchant, spec_id, price="10000")
    with env.session(write=False) as conn:
        assert int(repo.spec_by_id(conn, spec_id)["price_cents"]) == 999_900


def test_create_dish_rejects_bad_specs_without_writing_rows(env) -> None:
    """建菜时规格价格非法：整条事务回滚，不留半成品菜品。"""
    before = env.count("dishes")
    with pytest.raises(ValidationError):
        with env.session() as conn:
            env.services.catalog.create_dish(
                conn, env.merchant, env.shop_id, name="坏价格菜",
                category_id=env.category_id("主食"),
                specs=[{"name": "标准份", "price": "0", "stock": 10}],
            )
    assert env.count("dishes") == before
    with env.session(write=False) as conn:
        assert repo.one(conn, "SELECT id FROM dishes WHERE name = '坏价格菜'") is None


def test_cart_only_keeps_one_shop(env) -> None:
    """购物车只保留同一店铺的商品，加入第二家店的菜被拒且原样不动。"""
    other = env.second_shop()
    mine = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(mine, 1)

    with pytest.raises(Conflict) as err:
        with env.session() as conn:
            env.services.cart.add(conn, env.customer, int(other["spec_id"]), 1)
    assert "同一店铺" in err.value.message
    assert err.value.status == 409
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 1


def test_cart_qty_zero_removes_and_99_is_the_cap(env) -> None:
    """数量为 0 表示移除，单行上限 99；累加后超过 99 也被拒。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 1)
    with env.session(write=False) as conn:
        item_id = int(repo.cart_row(conn, env.customer.id, spec)["id"])

    with env.session() as conn:
        assert env.services.cart.update_qty(conn, env.customer, item_id, 0) == "removed"
    assert env.count("cart_items", "customer_id = ?", (env.customer.id,)) == 0

    env.add_to_cart(spec, 1)
    with env.session(write=False) as conn:
        item_id = int(repo.cart_row(conn, env.customer.id, spec)["id"])
    with env.session() as conn:
        assert env.services.cart.update_qty(conn, env.customer, item_id, 99) == "updated"
    with env.session(write=False) as conn:
        assert int(repo.cart_row(conn, env.customer.id, spec)["qty"]) == 99

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.cart.update_qty(conn, env.customer, item_id, 100)
    assert "99" in err.value.message

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.cart.add(conn, env.customer, spec, 1)
    assert "99" in err.value.message
    with env.session(write=False) as conn:
        assert int(repo.cart_row(conn, env.customer.id, spec)["qty"]) == 99


def test_cart_flags_price_change_after_repricing(env) -> None:
    """加购后商家改价：购物车标出 price_changed 并给出新旧单价，小计按新价。"""
    spec = env.spec_id("梅菜肉饼饭", "小份")
    env.clear_cart()
    env.add_to_cart(spec, 1)

    with env.session() as conn:
        env.services.catalog.save_spec(conn, env.merchant, spec, price="20.00")
        view = env.services.cart.view(conn, env.customer)

    assert view["count"] == 1
    assert len(view["price_changed"]) == 1
    item = view["items"][0]
    assert item["price_changed"] is True
    assert item["price_yuan"] == "20.00"
    assert item["old_price_yuan"] == "18.00"
    assert item["amount_yuan"] == "20.00"
    assert view["subtotal"] == 2000
    assert view["delivery_fee"] == 300
    assert view["total"] == 2300
    assert view["unavailable"] == 0


def test_address_limit_is_ten(env) -> None:
    """收货地址最多 10 条，第 11 条被拒且不影响已有数据。"""
    assert env.count("addresses", "customer_id = ?", (env.customer.id,)) == 4
    for index in range(6):
        with env.session() as conn:
            env.services.address.create(
                conn, env.customer, contact="周文朋", phone="13900000002",
                detail=f"补充地址 {index} 栋 101 室",
            )
    assert env.count("addresses", "customer_id = ?", (env.customer.id,)) == 10

    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.address.create(conn, env.customer, contact="周文朋",
                                        phone="13900000002", detail="第 11 条 9 栋 101 室")
    assert "最多保存 10 个收货地址" in err.value.message
    assert env.count("addresses", "customer_id = ?", (env.customer.id,)) == 10


def test_address_phone_must_be_mainland_mobile(env) -> None:
    """手机号必须是 11 位大陆手机号，非法号码不落库。"""
    before = env.count("addresses", "customer_id = ?", (env.customer.id,))
    for phone in ("12345", "23800000000", "1390000000", ""):
        with pytest.raises(ValidationError) as err:
            with env.session() as conn:
                env.services.address.create(conn, env.customer, contact="周文朋",
                                            phone=phone, detail="一号楼 101 室")
        assert "手机号" in err.value.message
    assert env.count("addresses", "customer_id = ?", (env.customer.id,)) == before

    with env.session() as conn:
        new_id = env.services.address.create(conn, env.customer, contact="周文朋",
                                             phone="13712345678", detail="一号楼 102 室")
    with env.session(write=False) as conn:
        assert str(repo.address_by_id(conn, new_id, env.customer.id)["phone"]) == "13712345678"


def test_default_address_stays_unique(env) -> None:
    """默认地址唯一：新增默认地址会清掉旧的，切换默认同样只有一个。"""
    with env.session() as conn:
        first = env.services.address.create(conn, env.customer, contact="周文朋",
                                            phone="13900000002", detail="一号楼 101 室")
        second = env.services.address.create(conn, env.customer, contact="周文朋",
                                             phone="13900000002", detail="二号楼 202 室",
                                             is_default=True)
    with env.session(write=False) as conn:
        defaults = repo.many(conn, "SELECT id FROM addresses WHERE customer_id = ?"
                                   " AND is_default = 1 ORDER BY id", (env.customer.id,))
    assert [int(row["id"]) for row in defaults] == [second]
    assert first != second

    with env.session() as conn:
        env.services.address.set_default(conn, env.customer, first)
    with env.session(write=False) as conn:
        defaults = repo.many(conn, "SELECT id FROM addresses WHERE customer_id = ?"
                                   " AND is_default = 1 ORDER BY id", (env.customer.id,))
    assert [int(row["id"]) for row in defaults] == [first]


def test_address_without_building_number_can_still_be_saved(env) -> None:
    """楼栋门牌缺失允许保存，但标记 detail_incomplete 供下单前提示补充。"""
    with env.session() as conn:
        address_id = env.services.address.create(
            conn, env.customer, contact="周文朋", phone="13900000002",
            detail="图书馆东门快递柜",
        )
        listed = env.services.address.list_of(conn, env.customer)
        shop = Shop.from_row(repo.shop_by_id(conn, env.shop_id))
        found = [row for row in listed if int(row["id"]) == address_id][0]
        assert found["detail_incomplete"] is True
        check = env.services.address.check_delivery(
            env.services.address.get(conn, env.customer, address_id), shop
        )
    assert check["detail_incomplete"] is True
    assert check["out_of_range"] is False
    assert "在配送范围" in check["message"]


def test_address_out_of_range_is_flagged_and_suggests_pickup(env) -> None:
    """超出配送半径的地址仍可保存，但列表中标记超范围、提示自取。"""
    with env.session() as conn:
        shop = Shop.from_row(repo.shop_by_id(conn, env.shop_id))
        far_id = env.services.address.create(
            conn, env.customer, contact="周文朋", phone="13900000002",
            detail="校外公寓 8 栋 801 室",
            lat=shop.lat + 0.5, lng=shop.lng,
        )
        listed = env.services.address.list_of(conn, env.customer, shop)
        found = [row for row in listed if int(row["id"]) == far_id][0]
        check = env.services.address.check_delivery(
            env.services.address.get(conn, env.customer, far_id), shop
        )
    assert found["out_of_range"] is True
    assert found["distance_km"] > shop.radius_km
    assert check["out_of_range"] is True
    assert "自取" in check["message"]
    assert check["distance_km"] == round(found["distance_km"], 3)

    # 用这条地址下单会被拒，且提示里给出自取退路
    env.clear_cart()
    env.add_to_cart(env.spec_id(), 1)
    with pytest.raises(ValidationError) as err:
        with env.session() as conn:
            env.services.order.submit(conn, env.customer, idempotency_key="far-address",
                                      address_id=far_id)
    assert "自取" in err.value.message
    assert err.value.detail == {"pickup_available": True}
    assert env.count("orders") == 0


def test_dish_detail_and_missing_dish(env) -> None:
    """菜品详情返回规格列表；不存在的菜品 404。"""
    with env.session(write=False) as conn:
        detail = env.services.catalog.dish_detail(conn, env.dish_id("手工水饺"))
    assert detail["dish"]["name"] == "手工水饺"
    assert [spec["name"] for spec in detail["specs"]] == ["12 只", "18 只"]

    with pytest.raises(NotFound):
        with env.session(write=False) as conn:
            env.services.catalog.dish_detail(conn, 999_999)
