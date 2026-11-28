"""演示数据：一家店铺、六个账号、若干菜品与地址。

种子数据只在空库时写入，重复启动不会重复插入。
账号密码统一为 campus123，仅用于本地演示与测试。
"""

from __future__ import annotations

import sqlite3

from application.context import AppContext
from domain.enums import Role
from domain.geo import distance_km
from infrastructure import repositories as repo
from infrastructure.clock import to_db
from infrastructure.security import hash_password, new_salt

DEMO_PASSWORD = "campus123"
SHOP_LAT = 32.0585
SHOP_LNG = 118.7969

ACCOUNTS = [
    ("13800000000", "平台管理员", Role.ADMIN),
    ("13900000001", "胡陟邦", Role.MERCHANT),
    ("13900000002", "周文朋", Role.CUSTOMER),
    ("13900000003", "李同学", Role.CUSTOMER),
    ("13900000004", "王骑手", Role.RIDER),
    ("13900000005", "陈骑手", Role.RIDER),
]

CATEGORIES = [("主食", 1), ("小吃", 2), ("饮品", 3)]

# 菜品：(分类, 名称, 简介, [(规格, 单价元, 库存)])
DISHES = [
    ("主食", "梅菜肉饼饭", "现烤肉饼配米饭，招牌", [("小份", "18.00", 40), ("大份", "22.00", 25)]),
    ("主食", "卤肉饭", "慢卤三小时，配溏心蛋", [("标准份", "16.00", 30), ("加肉", "20.00", 15)]),
    ("小吃", "手工水饺", "猪肉白菜馅，12 只", [("12 只", "12.00", 60), ("18 只", "17.00", 40)]),
    ("小吃", "炸鸡柳", "现炸，可选辣度", [("小份", "10.00", 50), ("大份", "15.00", 30)]),
    ("饮品", "酸梅汤", "自熬，冰镇", [("中杯", "5.00", 100), ("大杯", "6.00", 80)]),
    ("饮品", "现磨豆浆", "无糖可选", [("中杯", "4.00", 100)]),
]

# 地址：(联系人, 手机号, 详情, 是否默认, 纬度偏移, 经度偏移)
ADDRESSES = [
    ("周文朋", "13900000002", "一号宿舍 3 栋 412 室", True, 0.0072, 0.0010),
    ("周文朋", "13900000002", "二号宿舍 5 栋 208 室", False, 0.0100, -0.0020),
    ("周文朋", "13900000002", "校外公寓 6 栋 301 室", False, 0.0280, 0.0040),
    ("周文朋", "13900000002", "图书馆东门自习区", False, -0.0060, 0.0030),
]


def seed_demo_data(conn: sqlite3.Connection, ctx: AppContext) -> bool:
    """写入演示数据；已有账号时直接返回 False。"""
    if int(repo.scalar(conn, "SELECT COUNT(*) FROM accounts")) > 0:
        return False
    now = to_db(ctx.clock.now())
    accounts: dict[str, int] = {}
    for phone, name, role in ACCOUNTS:
        salt = new_salt()
        accounts[phone] = repo.insert(
            conn, "accounts",
            {
                "phone": phone,
                "name": name,
                "role": str(role),
                "salt": salt,
                "password_hash": hash_password(DEMO_PASSWORD, salt),
                "status": "active",
                "failed_attempts": 0,
                "locked_until": None,
                "token_version": 1,
                "created_at": now,
            },
        )
    merchant_id = accounts["13900000001"]
    shop_id = repo.insert(
        conn, "shops",
        {
            "merchant_id": merchant_id,
            "name": "校园食刻 · 东门小吃",
            "address": "南京大学仙林校区东门 12 号铺",
            "phone": "13900000001",
            "open_time": "08:30",
            "close_time": "21:30",
            "status": "open",
            "radius_km": 3.0,
            "lat": SHOP_LAT,
            "lng": SHOP_LNG,
            # 演示环境默认"非营业时间临时开启接单"，保证任何时间点都能跑通流程
            "forced_open": 1,
            "review_status": "approved",
            "created_at": now,
        },
    )
    category_ids: dict[str, int] = {}
    for name, sort in CATEGORIES:
        category_ids[name] = repo.insert(
            conn, "categories", {"shop_id": shop_id, "name": name, "sort": sort}
        )
    for category, name, intro, specs in DISHES:
        dish_id = repo.insert(
            conn, "dishes",
            {
                "shop_id": shop_id,
                "category_id": category_ids[category],
                "name": name,
                "intro": intro,
                "image": "",
                "listed": 1,
                "created_at": now,
            },
        )
        for spec_name, price, stock in specs:
            cents = int(round(float(price) * 100))
            repo.insert(
                conn, "specs",
                {"dish_id": dish_id, "name": spec_name, "price_cents": cents,
                 "stock": stock, "sold_out": 0},
            )
    customer_id = accounts["13900000002"]
    for contact, phone, detail, is_default, dlat, dlng in ADDRESSES:
        lat = SHOP_LAT + dlat
        lng = SHOP_LNG + dlng
        repo.insert(
            conn, "addresses",
            {
                "customer_id": customer_id,
                "contact": contact,
                "phone": phone,
                "detail": detail,
                "is_default": 1 if is_default else 0,
                "lat": lat,
                "lng": lng,
                "distance_km": distance_km(SHOP_LAT, SHOP_LNG, lat, lng),
                "created_at": now,
            },
        )
    repo.insert(
        conn, "addresses",
        {
            "customer_id": accounts["13900000003"],
            "contact": "李同学",
            "phone": "13900000003",
            "detail": "三号宿舍 2 栋 101 室",
            "is_default": 1,
            "lat": SHOP_LAT + 0.0060,
            "lng": SHOP_LNG - 0.0015,
            "distance_km": distance_km(SHOP_LAT, SHOP_LNG, SHOP_LAT + 0.0060,
                                       SHOP_LNG - 0.0015),
            "created_at": now,
        },
    )
    return True
