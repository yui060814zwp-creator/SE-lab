"""配送端页面：抢单池、我的任务与配送执行。"""

from __future__ import annotations

from typing import Any

from domain.enums import DELIVERY_STATUS_LABELS, DeliveryStatus
from infrastructure.clock import local_text
from presentation.ui import (
    badge,
    card,
    empty,
    esc,
    form_button,
    layout,
    money,
    notice,
    stat_grid,
    status_badge,
)


def pool_page(account: Any, *, pool: list[Any], tasks: list[dict[str, Any]],
              today: dict[str, Any], flash: str | None = None, tone: str = "") -> str:
    """抢单池与我的任务。"""
    pool_cards = []
    for delivery in pool:
        pool_cards.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(delivery["shop_name"])}</b>
            <div class="no">{esc(delivery["delivery_no"])} ·
              {esc(local_text(delivery["created_at"]))}</div></div>
            {badge("待抢单", "warn")}</div>
          <div class="small muted">取餐点：{esc(delivery["shop_address"])}<br>
            送到：{esc(delivery["address_snapshot"])}</div>
          <div class="row between mt8">
            <div class="small">预计收入 <b style="color:#ff6b2c">¥4.00</b> ·
              订单金额 {money(delivery["total_cents"])}</div>
            {form_button(f'/rider/grab/{delivery["delivery_no"]}', "抢单", klass="btn small")}
          </div>
        </div>""")
    task_cards = []
    for item in tasks:
        delivery = item["delivery"]
        order = item["order"]
        status = str(delivery["status"])
        action = f'<a class="btn small" href="/rider/task/{esc(delivery["delivery_no"])}">配送执行</a>'
        task_cards.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(order["order_no"])}</b>
            <div class="no">{esc(delivery["delivery_no"])} ·
            接单 {esc(local_text(delivery["assigned_at"]))}</div></div>
            {badge(DELIVERY_STATUS_LABELS.get(status, status),
                   "info" if status in ("assigned", "picked") else "muted")}</div>
          <div class="small muted">取餐点：{esc(item["shop_address"])}<br>
            送到：{esc(item["address_snapshot"])}</div>
          <div class="row between mt8">
            {status_badge(order["status"])}
            {action}
          </div>
        </div>""")
    body = f"""
    {stat_grid([("今日完成", f'{today["done"]} 单'), ("今日收入", f'¥{today["income"]}'),
                ("进行中", f'{today["active"]} 单'), ("可抢单", f'{len(pool)} 单')],
               columns=4)}
    <div class="mt12"></div>
    {card("可抢单", "".join(pool_cards) if pool_cards else empty("暂无待抢订单，稍后再看看"),
          sub="先到先得，抢单成功请尽快到店取餐")}
    {card("我的任务", "".join(task_cards) if task_cards else empty("暂无进行中的任务"))}
    """
    return layout("抢单池", body, account=account, active="/rider",
                  flash=flash, tone=tone)


def tasks_page(account: Any, *, tasks: list[dict[str, Any]], flash: str | None = None,
               tone: str = "") -> str:
    """我的配送任务列表。"""
    cards = []
    for item in tasks:
        delivery = item["delivery"]
        order = item["order"]
        cards.append(f"""
        <div class="order-card">
          <div class="top"><div><b>{esc(order["order_no"])}</b>
            <div class="no">{esc(delivery["delivery_no"])}</div></div>
            {status_badge(order["status"])}</div>
          <div class="small muted">送到：{esc(item["address_snapshot"])}</div>
          <div class="row between mt8">
            {badge(DELIVERY_STATUS_LABELS.get(str(delivery["status"]), ""), "info")}
            <a class="btn small" href="/rider/task/{esc(delivery["delivery_no"])}">配送执行</a>
          </div>
        </div>""")
    body = f"""
    <div class="tabs"><a class="on" href="/rider/tasks">全部任务</a>
      <a href="/rider">去抢单池</a></div>
    {card("我的配送", "".join(cards) if cards else empty("还没有接过单"))}
    """
    return layout("我的配送", body, account=account, active="/rider/tasks",
                  flash=flash, tone=tone)


def task_page(account: Any, *, item: dict[str, Any], flash: str | None = None,
              tone: str = "") -> str:
    """配送执行：取餐、送达、配送失败与改为自取。"""
    delivery = item["delivery"]
    order = item["order"]
    status = str(delivery["status"])
    actions = []
    if status == DeliveryStatus.ASSIGNED:
        actions.append(f"""
        <form method="post" action="/rider/task/{esc(delivery["delivery_no"])}/pick"
              class="row mt8">
          <input name="pick_code" placeholder="输入取餐码" style="width:auto" required>
          <button class="btn" type="submit">确认取餐</button>
        </form>""")
        actions.append(form_button(f'/rider/task/{esc(delivery["delivery_no"])}/switch-pickup',
                                   "改为自取", klass="btn small ghost"))
    elif status == DeliveryStatus.PICKED or str(delivery["void_reason"] or "").startswith("改为自取"):
        actions.append(form_button(f'/rider/task/{esc(delivery["delivery_no"])}/deliver',
                                   "确认送达", klass="btn ok"))
        fail_options = "".join(
            f'<option value="{esc(reason)}">{esc(reason)}</option>'
            for reason in ("联系不上顾客", "地址错误", "顾客拒收", "其他")
        )
        actions.append(
            f'<form class="inline" method="post"'
            f' action="/rider/task/{esc(delivery["delivery_no"])}/fail">'
            f'<select name="reason" style="width:auto">{fail_options}</select>'
            f'<button class="btn small danger" type="submit">配送失败</button></form>'
        )
    else:
        actions.append('<span class="small muted">当前状态无可执行操作</span>')
    body = f"""
    {card(f'配送执行 · {esc(delivery["delivery_no"])}', f'''
      <div class="row between">
        <div>{badge(DELIVERY_STATUS_LABELS.get(status, status), "info")}</div>
        {status_badge(order["status"])}
      </div>
      <div class="kv mt12">
        <dt>取餐点</dt><dd>{esc(item["shop_name"])}<br>{esc(item["shop_address"])}</dd>
        <dt>顾客</dt><dd>{esc(item["contact"])} {esc(item["phone"])}</dd>
        <dt>送到</dt><dd>{esc(item["address"])}</dd>
        <dt>取餐码</dt><dd class="mono">{esc(delivery["pick_code"])}</dd>
        <dt>订单金额</dt><dd>{money(order["total_cents"])}</dd>
      </div>
      {'' if item["address_visible"] else
       '<p class="tiny muted">完整地址仅在配送期间可见，送达 1 小时后自动不可见。</p>'}
      <div class="row wrap mt8">{''.join(actions)}</div>
    ''')}
    {card("记录", f'''
      <div class="kv">
        <dt>接单时间</dt><dd>{esc(local_text(delivery["assigned_at"]))}</dd>
        <dt>取餐时间</dt><dd>{esc(local_text(delivery["picked_at"]))}</dd>
        <dt>送达时间</dt><dd>{esc(local_text(delivery["delivered_at"]))}</dd>
        {('<dt>作废原因</dt><dd>' + esc(delivery["void_reason"]) + '</dd>')
         if delivery["void_reason"] else ''}
        {('<dt>失败原因</dt><dd>' + esc(delivery["fail_reason"]) + '</dd>')
         if delivery["fail_reason"] else ''}
      </div>''')}
    <div class="center"><a class="btn ghost" href="/rider">返回抢单池</a></div>
    """
    return layout("配送执行", body, account=account, active="/rider",
                  flash=flash, tone=tone)


def notices_page(account: Any, items: list[Any], flash: str | None = None,
                 tone: str = "") -> str:
    """站内通知列表（配送人员与商家共用）。"""
    rows = "".join(
        f'<div class="order-card"><div class="top"><div><b>{esc(row["title"])}</b>'
        f'<div class="no">{esc(local_text(row["created_at"]))}</div></div></div>'
        f'<div class="small">{esc(row["body"])}</div></div>'
        for row in items
    )
    body = f"""
    {card("站内通知", rows if rows else empty("暂无通知"))}
    """
    return layout("通知", body, account=account, active="", flash=flash, tone=tone)


def notice_block(text: str, tone: str = "") -> str:
    """供页面复用的提示条。"""
    return notice(text, tone)
