"""校园食刻启动入口。

用法：
    python run.py serve                 # 启动 Web 服务（默认 http://127.0.0.1:8000）
    python run.py demo                  # 在命令行跑一遍完整订单生命周期
    python run.py seed --history        # 重建演示数据并补齐近一周的订单
    python run.py jobs                  # 只跑一次超时扫描任务
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
import time

from application.container import Services
from config import Settings
from infrastructure import repositories as repo
from infrastructure.clock import local_full
from infrastructure.db import Database
from infrastructure.demo_flow import seed_cancelled_order, seed_history
from presentation.server import serve

# Windows 控制台默认 GBK，先把输出切到 UTF-8，避免中文与 ¥ 报编码错误
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def build_services(args: argparse.Namespace) -> Services:
    """按命令行参数装配服务。"""
    settings = Settings()
    if getattr(args, "db", None):
        settings = dataclasses.replace(settings, db_path=args.db)
    db = Database(settings.db_path)
    services = Services(db, settings)
    services.bootstrap(with_seed=True)
    return services


def cmd_serve(args: argparse.Namespace) -> int:
    """启动 Web 服务。"""
    services = build_services(args)
    serve(services, host=args.host, port=args.port)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """命令行演示完整生命周期，并顺带验证三条关键规则。"""
    services = build_services(args)
    with services.session() as conn:
        customer = services.account.login(
            conn, phone="13900000002", password="campus123"
        ).account
        merchant = services.account.login(
            conn, phone="13900000001", password="campus123"
        ).account
        rider = services.account.login(
            conn, phone="13900000004", password="campus123"
        ).account
        print("=" * 66)
        print("校园食刻 · 下单到送达全流程演示")
        print("=" * 66)
        specs = repo.many(conn, "SELECT s.* FROM specs s ORDER BY s.id LIMIT 2")
        for spec in specs:
            services.cart.add(conn, customer, int(spec["id"]),
                              qty=1 if spec is specs[0] else 2)
        cart = services.cart.view(conn, customer)
        print(f"[1] 购物车：{cart['count']} 件，商品小计 ¥{cart['subtotal'] / 100:.2f}，"
              f"合计 ¥{cart['total'] / 100:.2f}")
        address = repo.many(conn, "SELECT * FROM addresses WHERE customer_id = ?",
                            (customer.id,))[0]
        # 每次运行换一个幂等键，重复执行 demo 时不会命中上一次的订单
        demo_key = f"demo-{int(time.time() * 1000)}"
        result = services.order.submit(
            conn, customer, idempotency_key=demo_key,
            address_id=int(address["id"]), remark="少放辣",
        )
        print(f"[2] 提交订单：{result.order_no}，状态 {result.order['status']}，"
              f"金额 ¥{result.order['total_cents'] / 100:.2f}")
        duplicate = services.order.submit(
            conn, customer, idempotency_key=demo_key,
            address_id=int(address["id"]),
        )
        print(f"[3] 幂等重放：返回同一单？{duplicate.order_no == result.order_no}")
        paid = services.payment.sandbox_pay(conn, customer, result.order_no)
        print(f"[4] 支付回调：{paid['result']}，订单状态 "
              f"{repo.order_by_no(conn, result.order_no)['status']}")
        services.fulfillment.accept(conn, merchant, result.order_no)
        print(f"[5] 商家接单：{repo.order_by_no(conn, result.order_no)['status']}")
        served = services.fulfillment.serve(conn, merchant, result.order_no)
        print(f"[6] 出餐：生成配送单 {served['delivery_no']}，订单 "
              f"{repo.order_by_no(conn, result.order_no)['status']}")
        services.delivery.grab(conn, rider, served["delivery_no"])
        delivery = repo.delivery_by_no(conn, served["delivery_no"])
        print(f"[7] 骑手抢单：配送单 {delivery['status']}，取餐码 {delivery['pick_code']}")
        services.delivery.pick(conn, rider, served["delivery_no"],
                               str(delivery["pick_code"]))
        print("[8] 到店取餐：配送中")
        services.delivery.deliver(conn, rider, served["delivery_no"])
        final = repo.order_by_no(conn, result.order_no)
        print(f"[9] 送达：订单 {final['status']}")
        print("-" * 66)
        print("状态流水：")
        for entry in repo.ledger_of_order(conn, int(final["id"])):
            print(f"  {local_full(entry['created_at'])}  "
                  f"{entry['from_status'] or '（新建）':>16} → {entry['to_status']:<16}"
                  f" 事件 {entry['event']}")
        print("-" * 66)
        try:
            services.order.apply_event(
                conn, repo.order_by_no(conn, result.order_no), "merchant_accept",
                actor_id=merchant.id, actor_role=merchant.role,
            )
        except Exception as exc:  # pylint: disable=broad-except - 演示非法转换
            print(f"非法转换被拒绝：{exc}")
        stats = services.stats.shop_stats(conn, merchant, kind="day")
        print(f"经营统计：净营业额 ¥{stats.net_yuan}，订单量 {stats.order_total}，"
              f"平均接单 {stats.accept_text}，平均配送 {stats.delivery_text}，"
              f"数据截止 {stats.cutoff_text}")
        print("=" * 66)
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    """重建数据并可选补齐历史订单。"""
    settings = Settings()
    if getattr(args, "db", None):
        settings = dataclasses.replace(settings, db_path=args.db)
    db = Database(settings.db_path)
    db.init_schema()
    db.drop_all()
    services = Services(db, settings)
    services.bootstrap(with_seed=True)
    if args.history:
        created = seed_history(services, days=6)
        cancelled = seed_cancelled_order(services)
        print(f"已生成 {created} 笔历史订单，另加 1 笔拒单退款订单：{cancelled}")
    print(f"数据已重建：{settings.db_path}")
    return 0


def cmd_jobs(args: argparse.Namespace) -> int:
    """跑一次定时任务。"""
    services = build_services(args)
    result = services.run_jobs()
    for key, value in result.items():
        print(f"{key:<22}{value}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(description="校园食刻 · 外卖点餐与配送系统")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_parser = sub.add_parser("serve", help="启动 Web 服务")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000)
    serve_parser.add_argument("--db", default="")
    serve_parser.set_defaults(func=cmd_serve)

    demo_parser = sub.add_parser("demo", help="命令行跑一遍完整流程")
    demo_parser.add_argument("--db", default="")
    demo_parser.set_defaults(func=cmd_demo)

    seed_parser = sub.add_parser("seed", help="重建演示数据")
    seed_parser.add_argument("--db", default="")
    seed_parser.add_argument("--history", action="store_true", help="补近一周订单")
    seed_parser.set_defaults(func=cmd_seed)

    jobs_parser = sub.add_parser("jobs", help="跑一次超时扫描")
    jobs_parser.add_argument("--db", default="")
    jobs_parser.set_defaults(func=cmd_jobs)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
