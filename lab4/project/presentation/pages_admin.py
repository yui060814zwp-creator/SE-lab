"""平台管理端页面：数据总览、账号管理，以及四类角色共用的操作日志页。"""

from __future__ import annotations

from typing import Any

from domain.enums import LOG_TYPE_LABELS, ROLE_LABELS, SHOP_STATUS_LABELS
from infrastructure.clock import local_text
from presentation.ui import (
    badge,
    bars,
    card,
    empty,
    esc,
    form_button,
    layout,
    money,
    notice,
    stat_grid,
    status_badge,
    table,
)


def _log_summary(row: Any) -> str:
    """把改前改后压成一行摘要。"""
    before = str(row["before_json"] or "{}")
    after = str(row["after_json"] or "{}")
    if before == "{}" and after == "{}":
        return '<span class="muted">—</span>'
    return f'<span class="mono tiny">{esc(before[:60])} → {esc(after[:80])}</span>'


def overview_page(account: Any, data: dict[str, Any], flash: str | None = None,
                  tone: str = "") -> str:
    """管理端总览：指标、告警、店铺与最近订单。"""
    snapshot = data["snapshot"]
    alerts = []
    if data["failed_refund_total"]:
        alerts.append(notice(f'{data["failed_refund_total"]} 笔退款失败，需人工处理', "danger"))
    if data["denied_today"]:
        alerts.append(notice(f'今日记录 {data["denied_today"]} 次越权尝试（已拒绝并留痕）', "warn"))
    if data["pending_accept"]:
        alerts.append(notice(f'{data["pending_accept"]} 笔订单待商家接单', "warn"))
    if not alerts:
        alerts.append(notice("暂无异常告警", "ok"))
    shop_rows = [
        (esc(row["name"]), esc(SHOP_STATUS_LABELS.get(str(row["status"]), row["status"])),
         esc(row["address"]), esc(row["review_status"]))
        for row in data["shops"]
    ]
    recent_rows = [
        (f'<a href="/admin/order/{esc(row["order_no"])}">{esc(row["order_no"])}</a>',
         esc(row["shop_name"]), money(row["total_cents"]),
         status_badge(row["status"]))
        for row in data["recent_orders"]
    ]
    body = f"""
    {''.join(alerts)}
    {stat_grid([("今日净额", f'¥{snapshot["net_yuan"]}'),
                ("今日订单", f'{snapshot["orders"]} 单'),
                ("店铺数", f'{data["shop_total"]}'),
                ("账号数", f'{data["account_total"]}')], columns=4)}
    {card("角色分布", stat_grid([("顾客", f'{data["customer_total"]}'),
                                 ("商家", f'{data["merchant_total"]}'),
                                 ("配送人员", f'{data["rider_total"]}')]), sub="账号")}
    {card("店铺", table(["店铺", "营业状态", "地址", "状态"], shop_rows)
           + '<p class="tiny muted">管理员可查看全平台数据，但不得修改订单金额、支付状态与配送状态。'
             '订单问题只能走「作废 + 原因」。</p>')}
    {card("最近订单", table(["订单号", "店铺", "金额", "状态"], recent_rows, numeric=(2,)))}
    {card("异常与告警", f'''
      <div class="small">退款失败：{data["failed_refund_total"]} 笔 ·
        今日越权：{data["denied_today"]} 次 · 待接单：{data["pending_accept"]} 笔</div>
      <div class="mt8"><a class="btn small ghost" href="/logs?log_type=refund">查看退款日志</a>
        <a class="btn small ghost" href="/logs?log_type=permission_denied">查看越权日志</a>
      </div>''')}
    """
    return layout("平台总览", body, account=account, active="/admin", wide=True,
                  flash=flash, tone=tone)


def accounts_page(account: Any, data: dict[str, Any], *, keyword: str = "",
                  flash: str | None = None, tone: str = "") -> str:
    """账号管理：停用／启用。"""
    rows = []
    for row in data["accounts"]:
        disable = (form_button(f'/admin/accounts/{row["id"]}/disable', "停用",
                               klass="btn small danger", confirm="确认停用该账号？")
                   if row["status"] == "active" else
                   form_button(f'/admin/accounts/{row["id"]}/enable', "启用",
                               klass="btn small ok"))
        rows.append((
            esc(row["name"]), esc(row["phone"]),
            esc(ROLE_LABELS.get(str(row["role"]), row["role"])),
            badge("正常" if row["status"] == "active" else "已停用",
                  "ok" if row["status"] == "active" else "danger"),
            disable,
        ))
    body = f"""
    {card("账号", f'''
      <form method="get" action="/admin/accounts" class="toolbar">
        <input name="keyword" placeholder="手机号或姓名" value="{esc(keyword)}">
        <button class="btn small" type="submit">查询</button>
      </form>
      {table(["姓名", "手机号", "角色", "状态", "操作"], rows)}
      <p class="tiny muted">停用会立即使该账号已签发的登录凭证失效（强制下线）。</p>''')}
    <div class="center small muted">共 {data["total"]} 个账号 · 第 {data["page"]}/
      {data["pages"]} 页</div>
    """
    return layout("账号管理", body, account=account, active="/admin/accounts",
                  wide=True, flash=flash, tone=tone)


def logs_page(account: Any, *, rows: list[Any], total: int, page: int, pages: int,
              filters: dict[str, Any], flash: str | None = None, tone: str = "") -> str:
    """操作日志：时间、操作人、类型、对象与变更摘要。"""
    type_options = "".join(
        f'<option value="{value}"'
        f'{" selected" if filters.get("log_type") == value else ""}>{esc(text)}</option>'
        for value, text in LOG_TYPE_LABELS.items()
    )
    table_rows = []
    for row in rows:
        role_name = ROLE_LABELS.get(str(row["actor_role"]), str(row["actor_role"]))
        table_rows.append((
            esc(local_text(row["created_at"])),
            esc(role_name),
            esc(LOG_TYPE_LABELS.get(str(row["log_type"]), row["log_type"])),
            f'<span class="mono tiny">{esc(row["target_no"])}</span>',
            _log_summary(row),
            f'<span class="mono tiny">{esc(row["ip"])}</span>',
        ))
    body = f"""
    {card("操作日志", f'''
      <form method="get" action="/logs" class="toolbar">
        <input name="target_no" placeholder="对象编号（订单号/菜品ID）"
               value="{esc(filters.get("target_no", ""))}">
        <select name="log_type"><option value="">全部类型</option>{type_options}</select>
        <input type="date" name="date_from" value="{esc(filters.get("date_from", ""))}"
               style="width:auto">
        <input type="date" name="date_to" value="{esc(filters.get("date_to", ""))}"
               style="width:auto">
        <button class="btn small" type="submit">查询</button>
        <a class="btn small ghost" href="/logs">重置</a>
      </form>
      {table(["时间", "角色", "类型", "对象", "变更摘要", "IP"], table_rows)
       if table_rows else empty("没有符合条件的日志")}
      <p class="tiny muted">日志只读、只追加，保留 ≥ 180 天；任何角色都没有修改与删除入口。
      单页最多 50 条。</p>''')}
    <div class="center small muted">共 {total} 条 · 第 {page}/{pages} 页</div>
    """
    return layout("操作日志", body, account=account, active="/logs", wide=True,
                  flash=flash, tone=tone)


def order_admin_page(account: Any, detail: dict[str, Any], *, flash: str | None = None,
                     tone: str = "") -> str:
    """管理员查看订单：可作废，不能改金额。"""
    order = detail["order"]
    items = [
        (esc(row["dish_name"]), esc(row["spec_name"]), str(row["qty"]),
         money(row["amount_cents"]))
        for row in detail["items"]
    ]
    body = f"""
    {card(f'订单 {esc(order["order_no"])}', f'''
      <div class="row between"><div><b>{money(order["total_cents"])}</b></div>
        {status_badge(order["status"])}</div>
      <div class="small muted mt8">{esc(order["shop_name"])} ·
        下单 {esc(local_text(order["created_at"]))} ·
        地址 {esc(order["address_snapshot"])}</div>
      {table(["菜品", "规格", "数量", "金额"], items, numeric=(2, 3))}
      <div class="row wrap mt8">
        <form class="inline" method="post" action="/admin/order/{esc(order["order_no"])}/void">
          <input name="reason" placeholder="作废原因" style="width:200px" required>
          <button class="btn small danger" type="submit">作废订单</button>
        </form>
        <form class="inline" method="post" action="/admin/order/{esc(order["order_no"])}/amount">
          <input name="amount" placeholder="直接改金额？（会被拒绝）" style="width:220px">
          <button class="btn small ghost" type="submit">提交改金额</button>
        </form>
      </div>
      <p class="tiny muted">管理员对订单只能作废并填写原因；修改金额会被拒绝并记录一条越权日志。</p>''')}
    <div class="center"><a class="btn ghost" href="/admin">返回总览</a></div>
    """
    return layout("订单详情", body, account=account, active="/admin", wide=True,
                  flash=flash, tone=tone)


def platform_stats_page(account: Any, *, stats: Any, shops: list[dict[str, Any]],
                        flash: str | None = None, tone: str = "") -> str:
    """全平台统计。"""
    shop_rows = [
        (esc(item["shop"]["name"]), f'¥{item["net_yuan"]}', str(item["orders"]),
         str(item["cancelled"]))
        for item in shops
    ]
    body = f"""
    {stat_grid([("平台净额", f'¥{stats.net_yuan}'), ("订单量", f'{stats.order_total}'),
                ("退款金额", f'¥{stats.refund_yuan}'), ("取消率", stats.cancel_rate_text)],
               columns=4)}
    {card("近 7 日成交额", bars(stats.daily), sub=f'截止 {stats.cutoff_text}')}
    {card("分店铺", table(["店铺", "净额", "订单量", "取消"], shop_rows, numeric=(1, 2, 3)))}
    """
    return layout("平台统计", body, account=account, active="/admin", wide=True,
                  flash=flash, tone=tone)
