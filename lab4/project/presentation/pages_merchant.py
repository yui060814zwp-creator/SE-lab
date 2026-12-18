"""商家端页面：接单工作台、菜品与规格管理、经营统计。"""

from __future__ import annotations

from typing import Any

from domain.enums import SHOP_STATUS_LABELS, DeliveryStatus, ShopStatus
from infrastructure.clock import local_text
from presentation.ui import (
    badge,
    bars,
    card,
    empty,
    esc,
    form_button,
    layout,
    line,
    money,
    stat_grid,
    status_badge,
    table,
)

SHOP_STATUS_ORDER = (ShopStatus.OPEN, ShopStatus.RESTING, ShopStatus.PAUSED)


def workbench_page(account: Any, *, shop: Any, shops: list[Any],
                   workbench: dict[str, Any], flash: str | None = None,
                   tone: str = "") -> str:
    """接单工作台：营业状态、今日指标、三段订单与指派。"""
    status_buttons = []
    for status in SHOP_STATUS_ORDER:
        klass = "btn small" if str(shop["status"]) == str(status) else "btn small ghost"
        status_buttons.append(
            f'<form class="inline" method="post" action="/merchant/shop/status">'
            f'<input type="hidden" name="status" value="{esc(status)}">'
            f'<input type="hidden" name="shop_id" value="{shop["id"]}">'
            f'<button class="{klass}" type="submit">{esc(SHOP_STATUS_LABELS[str(status)])}'
            f"</button></form>"
        )
    snapshot = workbench["snapshot"]
    shop_selector = ""
    if len(shops) > 1:
        options = "".join(
            f'<option value="{row["id"]}"'
            f'{" selected" if int(row["id"]) == int(shop["id"]) else ""}>'
            f'{esc(row["name"])}</option>' for row in shops
        )
        shop_selector = (
            f'<form method="get" action="/merchant" class="row">'
            f'<select name="shop_id" onchange="this.form.submit()">{options}</select></form>'
        )
    pending_rows = []
    for item in workbench["pending"]:
        order = item["order"]
        left = int(item["seconds_left"])
        klass = "danger" if left < 120 else "warn"
        pending_rows.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(order["order_no"])}</b>
            <div class="no">{esc(local_text(order["paid_at"]))} 支付 ·
            剩余 {left // 60} 分 {left % 60} 秒</div></div>
            {badge("待接单", klass)}</div>
          <div class="row between">
            <div class="small muted">共 {order["item_count"]} 件</div>
            <div><b>{money(order["total_cents"])}</b></div>
          </div>
          <div class="row wrap mt8">
            {form_button(f'/merchant/orders/{order["order_no"]}/accept', "接单", klass="btn small")}
            <form class="inline" method="post"
                  action="/merchant/orders/{esc(order["order_no"])}/reject">
              <select name="reason" style="width:auto">
                <option value="">拒单原因…</option>
                <option value="缺货">缺货</option>
                <option value="打烊">打烊</option>
                <option value="地址超范围">地址超范围</option>
                <option value="其他">其他</option>
              </select>
              <button class="btn small danger" type="submit">拒单</button>
            </form>
            <a class="btn small ghost"
               href="/merchant/orders/{esc(order["order_no"])}">明细</a>
          </div>
        </div>""")
    preparing_rows = []
    for order in workbench["preparing"]:
        preparing_rows.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(order["order_no"])}</b>
            <div class="no">接单 {esc(local_text(order["accepted_at"]))}</div></div>
            {status_badge(order["status"])}</div>
          <div class="row wrap mt8">
            {form_button(f'/merchant/orders/{order["order_no"]}/serve', "出餐", klass="btn small")}
            {form_button(f'/merchant/orders/{order["order_no"]}/agree-cancel',
                         "同意取消", klass="btn small ghost")}
            <a class="btn small ghost" href="/merchant/orders/{esc(order["order_no"])}">明细</a>
          </div>
        </div>""")
    delivery_rows = []
    for pair in workbench["pending_delivery"]:
        order = pair["order"]
        delivery = pair["delivery"]
        rider_options = "".join(
            f'<option value="{row["id"]}">{esc(row["name"])}</option>'
            for row in workbench["riders"]
        )
        assign = ""
        if order["delivery_type"] == "pickup":
            assign = form_button(f'/merchant/orders/{order["order_no"]}/pickup-done',
                                 "顾客已取餐", klass="btn small ok")
        elif delivery is not None and delivery["status"] == DeliveryStatus.WAITING:
            assign = (
                f'<form class="inline" method="post"'
                f' action="/merchant/delivery/{esc(delivery["delivery_no"])}/assign">'
                f'<select name="rider_id" style="width:auto">{rider_options}</select>'
                f'<button class="btn small" type="submit">指派</button></form>'
            )
        elif delivery is not None:
            assign = (
                f'{badge("已指派", "info")} '
                + form_button(f'/merchant/delivery/{esc(delivery["delivery_no"])}/withdraw',
                              "撤回指派", klass="btn small ghost")
            )
        delivery_rows.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(order["order_no"])}</b>
            <div class="no">出餐 {esc(local_text(order["served_at"]))} ·
            {esc("到店自取" if order["delivery_type"] == "pickup" else "等待配送")}</div></div>
            {status_badge(order["status"])}</div>
          <div class="row wrap mt8">{assign}
            {form_button(f'/merchant/orders/{order["order_no"]}/cancel', "取消订单",
                         klass="btn small ghost")}
            <a class="btn small ghost" href="/merchant/orders/{esc(order["order_no"])}">明细</a>
          </div>
        </div>""")
    body = f"""
    {card(esc(shop["name"]), f'''
      <div class="row between wrap">
        <div class="small muted">{esc(shop["address"])}<br>
          营业时间 {esc(shop["open_time"])}–{esc(shop["close_time"])} ·
          当前 {badge(SHOP_STATUS_LABELS[str(shop["status"])],
                    "ok" if shop["status"] == "open" else "warn")}</div>
        <div class="row">{''.join(status_buttons)}</div>
      </div>
      <p class="tiny muted">切换营业状态后顾客端立即生效；休息中仍可浏览但不可下单。
      已有待接单订单不受影响，仍需处理。</p>''', sub="店铺")}
    {shop_selector}
    {stat_grid([("今日营业额", f'¥{snapshot["paid_yuan"]}'),
                ("今日净额", f'¥{snapshot["net_yuan"]}'),
                ("今日订单", f'{snapshot["orders"]} 单'),
                ("今日取消", f'{snapshot["cancelled"]} 单')], columns=4)}
    <div class="mt12"></div>
    {card("待接单", "".join(pending_rows) if pending_rows else empty("暂无待接单订单"),
          sub="5 分钟未接单自动取消并退款")}
    {card("制作中", "".join(preparing_rows) if preparing_rows else empty("暂无制作中订单"))}
    {card("待配送", "".join(delivery_rows) if delivery_rows else empty("暂无待配送订单"))}
    """
    return layout("接单工作台", body, account=account, active="/merchant",
                  wide=True, flash=flash, tone=tone)


def menu_page(account: Any, *, dishes: list[dict[str, Any]],
              categories: list[Any], flash: str | None = None, tone: str = "") -> str:
    """菜品与规格管理：改价、库存、售罄、上下架与删除。"""
    blocks = []
    for dish in dishes:
        spec_rows = []
        for spec in dish["specs"]:
            spec_rows.append(f"""
            <tr>
              <td>{esc(spec["name"])}</td>
              <td class="num">
                <form class="inline" method="post" action="/merchant/spec/{spec["id"]}">
                  <input name="price" value="{spec["price_cents"] / 100:.2f}"
                         style="width:76px" class="small">
                  <input name="stock" value="{spec["stock"]}" style="width:62px" class="small">
                  <label class="tiny muted"><input type="checkbox" name="sold_out" value="1"
                    {"checked" if spec["sold_out"] else ""} style="width:auto"> 售罄</label>
                  <button class="btn small ghost" type="submit">保存</button>
                </form>
              </td>
            </tr>""")
        listed = "已上架" if dish["listed"] else "未上架"
        blocks.append(card(
            f'{dish["name"]} · {listed}',
            f'''
            <div class="small muted">{esc(dish["intro"])} · 分类 {esc(dish["category_name"])}
              · 展示价 ¥{dish["min_price_cents"] / 100:.2f}</div>
            {table(["规格", "价格 / 库存 / 售罄"], spec_rows, numeric=())}
            <div class="row wrap mt8">
              {form_button(f'/merchant/dish/{dish["id"]}/listed', "下架" if dish["listed"] else "上架",
                           name="listed", value="0" if dish["listed"] else "1")}
              {form_button(f'/merchant/dish/{dish["id"]}/delete', "删除", klass="btn small ghost",
                           confirm="有历史订单的菜品将转为下架，确认继续？")}
            </div>
            <p class="tiny muted">有历史订单的菜品只能下架；改价不影响已支付订单的价格快照。</p>
            ''',
        ))
    category_options = "".join(
        f'<option value="{row["id"]}">{esc(row["name"])}</option>' for row in categories
    )
    body = f"""
    {''.join(blocks) if blocks else card("菜品", empty("还没有菜品，先新增一道"))}
    {card("新增菜品", f'''
      <form method="post" action="/merchant/dish">
        <label class="field"><span>菜品名称</span><input name="name" required></label>
        <label class="field"><span>简介</span><input name="intro"></label>
        <label class="field"><span>分类</span>
          <select name="category_id">{category_options}</select></label>
        <div class="row">
          <label class="field grow"><span>默认规格名</span>
            <input name="spec_name" value="标准份" required></label>
          <label class="field grow"><span>价格（元）</span>
            <input name="price" value="18.00" required></label>
          <label class="field grow"><span>库存</span>
            <input name="stock" value="50" required></label>
        </div>
        <button class="btn block mt8" type="submit">保存（默认未上架）</button>
      </form>''')}
    """
    return layout("菜品与规格", body, account=account, active="/merchant/menu",
                  wide=True, flash=flash, tone=tone)


def stats_page(account: Any, *, stats: Any, period_kind: str,
               flash: str | None = None, tone: str = "") -> str:
    """经营统计：口径固定的指标、柱状图与销量排行。"""
    tabs = "".join(
        f'<a class="{"on" if period_kind == key else ""}" href="/merchant/stats?period={key}">'
        f'{esc(text)}</a>'
        for key, text in (("day", "今日"), ("week", "本周"), ("month", "本月"),
                          ("last7", "近 7 天"))
    )
    top_rows = [
        (esc(item["name"]), str(item["qty"]), f'¥{item["amount"]}')
        for item in stats.top_dishes
    ]
    fail_rows = [(esc(item["reason"]), str(item["count"])) for item in stats.fail_reasons]
    body = f"""
    {card("统计区间", f'''
      <div class="tabs">{tabs}</div>
      <form method="get" action="/merchant/stats" class="row wrap">
        <input type="date" name="start" value="" style="width:auto">
        <input type="date" name="end" value="" style="width:auto">
        <button class="btn small ghost" type="submit">自定义区间</button>
        <span class="tiny muted">数据截止 {esc(stats.cutoff_text)}（每小时刷新）· 区间 ≤ 90 天</span>
      </form>
      <div class="tiny muted mt8">当前：{esc(stats.period.label)}</div>''')}
    {stat_grid([("净营业额", f'¥{stats.net_yuan}', f'支付 ¥{stats.paid_yuan}'),
                ("订单量", f'{stats.order_total}', f'完成 {stats.completed} 单'),
                ("平均接单时长", stats.accept_text, "接单 − 支付"),
                ("平均配送时长", stats.delivery_text, "送达 − 骑手接单")], columns=4)}
    {card("近 7 日成交额", bars(stats.daily) if stats.daily else empty("暂无成交数据"),
          sub="按支付时间归集")}
    {card("销量排行", table(["菜品", "销量", "金额"], top_rows, numeric=(1, 2))
           if top_rows else empty("暂无销量数据"))}
    {card("取消与退款", line("取消订单", f"{stats.cancelled} 单")
           + line("取消率", stats.cancel_rate_text)
           + line("退款金额", f"¥{stats.refund_yuan}")
           + (table(["配送失败原因", "次数"], fail_rows, numeric=(1,)) if fail_rows else ""))}
    <p class="tiny muted">净营业额 = 支付成功金额 − 已退款金额；退款按退款发生时间计入对应区间，
    不回改历史营业额。退款失败的订单进入人工处理队列。</p>
    """
    return layout("经营统计", body, account=account, active="/merchant/stats",
                  wide=True, flash=flash, tone=tone)
