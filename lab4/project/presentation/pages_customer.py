"""顾客端页面：登录、店铺点餐、购物车、确认订单、支付、订单与地址。

页面结构与实验二的顾客端 8 屏一一对应，真实数据由服务层提供。
"""

from __future__ import annotations

from typing import Any

from domain.enums import ORDER_STATUS_LABELS, ROLE_LABELS, DeliveryType, OrderStatus
from infrastructure.clock import local_text
from presentation.ui import (
    badge,
    card,
    empty,
    esc,
    form_button,
    layout,
    line,
    money,
    notice,
    stat_grid,
    status_badge,
    table,
    timeline,
)

LANDMARKS: list[tuple[str, float, float]] = [
    ("校内 · 一号宿舍（约 0.8 km）", 0.0072, 0.0010),
    ("校内 · 图书馆（约 0.7 km）", -0.0060, 0.0030),
    ("校内 · 体育馆（约 1.5 km）", 0.0130, 0.0020),
    ("校外 · 学生公寓（约 3.2 km，超范围）", 0.0280, 0.0040),
]

ORDER_TABS = [
    ("", "全部"),
    (OrderStatus.PENDING_PAYMENT, "待支付"),
    (OrderStatus.PENDING_ACCEPT, "待接单"),
    (OrderStatus.PREPARING, "制作中"),
    (OrderStatus.PENDING_DELIVERY, "待配送"),
    (OrderStatus.DELIVERING, "配送中"),
    (OrderStatus.COMPLETED, "已完成"),
]


def login_page(flash: str | None = None, tone: str = "", mode: str = "login") -> str:
    """登录与注册页（同一页切换）。"""
    if mode == "register":
        role_options = "".join(
            f'<label><input type="radio" name="role" value="{esc(role)}"'
            f'{" checked" if role == "customer" else ""}>{esc(text)}</label>'
            for role, text in (("customer", "顾客"), ("merchant", "商家"),
                               ("rider", "配送人员"))
        )
        body = f"""
        <form method="post" action="/register">
          <label class="field"><span>手机号</span>
            <input name="phone" placeholder="11 位手机号" autocomplete="off" required></label>
          <label class="field"><span>姓名 / 昵称</span>
            <input name="name" placeholder="用于订单展示" required></label>
          <label class="field"><span>密码</span>
            <input name="password" type="password" placeholder="至少 6 位" required></label>
          <div class="field"><span class="small muted">注册身份</span>
            <div class="role-tabs">{role_options}</div></div>
          <button class="btn block" type="submit">注册</button>
        </form>
        <p class="center small mt12"><a href="/login">已有账号，去登录</a></p>
        """
    else:
        body = """
        <form method="post" action="/login">
          <label class="field"><span>手机号</span>
            <input name="phone" placeholder="11 位手机号" autocomplete="off" required></label>
          <label class="field"><span>密码</span>
            <input name="password" type="password" placeholder="密码" required></label>
          <button class="btn block" type="submit">登录</button>
        </form>
        <p class="center small mt12"><a href="/register">没有账号？立即注册</a></p>
        <div class="card mt12 small muted">
          <b>演示账号（密码均为 campus123）</b><br>
          顾客 13900000002 · 商家 13900000001<br>
          配送 13900000004 · 管理员 13800000000
        </div>
        """
    return layout(
        "登录",
        f"""
        <div class="login-wrap">
          <div class="brand">校园<span>食刻</span></div>
          <h1>校园里的热饭</h1>
          <div class="sub">校园及周边外卖点餐与配送 · 手机浏览器直接打开</div>
          {notice(flash, tone)}
          {body}
        </div>
        """,
    )


def shop_page(account: Any, shop: Any, menu: dict[str, Any], *,
              filters: dict[str, Any], can_order: tuple[bool, str],
              cart_count: int, flash: str | None = None, tone: str = "") -> str:
    """店铺页：营业状态、筛选、菜品与规格选择。"""
    allowed, reason = can_order
    state_badge = badge(reason, "ok" if allowed else "warn")
    categories = "".join(
        f'<option value="{row["id"]}"'
        f'{" selected" if str(filters.get("category")) == str(row["id"]) else ""}>'
        f'{esc(row["name"])}</option>'
        for row in menu["categories"]
    )
    blocks = []
    for category, dishes in menu["groups"].items():
        rows = []
        for dish in dishes:
            spec_options = []
            for spec in dish["specs"]:
                suffix = "" if (spec["stock"] > 0 and not spec["sold_out"]) else "（售罄）"
                disabled = " disabled" if (spec["stock"] <= 0 or spec["sold_out"]) else ""
                spec_options.append(
                    f'<option value="{spec["id"]}"{disabled}>'
                    f'{esc(spec["name"])} · ¥{spec["price_cents"] / 100:.2f}{suffix}'
                    f'</option>'
                )
            sold_out = not dish["available_specs"]
            klass = "dish sold-out" if sold_out else "dish"
            action = (
                '<button class="btn small" type="submit" disabled>售罄</button>'
                if sold_out else
                '<button class="btn small" type="submit">加购</button>'
            )
            rows.append(f"""
            <div class="{klass}">
              <div class="thumb">{esc(dish["name"][:2])}</div>
              <div class="grow">
                <div class="name">{esc(dish["name"])}</div>
                <div class="intro">{esc(dish["intro"])}</div>
                <div class="row between">
                  <div class="price">¥{dish["min_price_cents"] / 100:.2f}
                    <small>起 · 库存 {dish["total_stock"]}</small></div>
                </div>
                <form method="post" action="/cart/add" class="row mt8">
                  <input type="hidden" name="dish_id" value="{dish["id"]}">
                  <select name="spec_id" class="grow">{"".join(spec_options)}</select>
                  {action}
                </form>
              </div>
            </div>
            """)
        blocks.append(card(category, "".join(rows)))
    body = f"""
    {card(esc(shop["name"]), f'''
      <div class="row between">
        <div class="grow small muted">{esc(shop["address"])}<br>
        营业时间 {esc(shop["open_time"])}–{esc(shop["close_time"])}
        · 配送范围 {shop["radius_km"]:.1f} km · 配送费 ¥{300 / 100:.2f}</div>
        {state_badge}
      </div>''', sub="店铺")}
    <form method="get" action="/shop" class="card">
      <div class="toolbar" style="margin:0">
        <input name="keyword" placeholder="搜索菜品" value="{esc(filters.get("keyword", ""))}">
        <select name="category"><option value="">全部分类</option>{categories}</select>
        <input name="price_min" placeholder="最低价" value="{esc(filters.get("price_min", ""))}"
               style="width:84px">
        <input name="price_max" placeholder="最高价" value="{esc(filters.get("price_max", ""))}"
               style="width:84px">
        <label class="small muted"><input type="checkbox" name="in_stock" value="1"
          {"checked" if filters.get("in_stock") else ""} style="width:auto"> 仅看有货</label>
        <button class="btn small" type="submit">筛选</button>
        <a class="btn small ghost" href="/shop">重置</a>
      </div>
    </form>
    {''.join(blocks) if blocks else card('菜品', empty('没有符合条件的菜品，试试其他筛选条件'))}
    <div class="card row between">
      <div class="small muted">购物车 {cart_count} 件</div>
      <a class="btn" href="/cart">去购物车</a>
    </div>
    """
    return layout("点餐", body, account=account, active="/shop", flash=flash, tone=tone)


def cart_page(account: Any, cart: dict[str, Any], *, flash: str | None = None,
              tone: str = "") -> str:
    """购物车页：改价提示、售罄置灰、数量与小计。"""
    if not cart["items"]:
        body = card("购物车", empty("购物车还是空的，去店里挑点吃的吧"),
                    extra='<div class="center"><a class="btn" href="/shop">去点餐</a></div>')
        return layout("购物车", body, account=account, active="/cart", flash=flash, tone=tone)
    warn = ""
    if cart["price_changed"]:
        names = "、".join(
            f'{item["dish_name"]}（{item["old_price_yuan"]} 元 → {item["price_yuan"]} 元）'
            for item in cart["price_changed"]
        )
        warn = notice(f"价格变动：{names}，确认后按新价结算", "warn")
    rows = []
    for item in cart["items"]:
        klass = "dish" + ("" if item["available"] else " sold-out")
        reason = (f'<div class="tiny" style="color:#b42318">{esc(item["unavailable_reason"])}'
                  f'，不可选中</div>') if item["unavailable_reason"] else ""
        price = f'<span class="price">¥{item["price_yuan"]}</span>'
        if item["price_changed"]:
            price = (f'<span class="strike small">¥{item["old_price_yuan"]}</span> '
                     f'{price}')
        rows.append(f"""
        <div class="{klass}">
          <div class="thumb">{esc(item["dish_name"][:2])}</div>
          <div class="grow">
            <div class="name">{esc(item["dish_name"])} · {esc(item["spec_name"])}</div>
            <div class="row between">
              {price}
              <div class="row">
                <form method="post" action="/cart/qty">
                  <input type="hidden" name="item_id" value="{item["id"]}">
                  <input type="hidden" name="qty" value="{item["qty"] - 1}">
                  <button class="btn small ghost" type="submit">−</button>
                </form>
                <b style="min-width:22px;text-align:center">{item["qty"]}</b>
                <form method="post" action="/cart/qty">
                  <input type="hidden" name="item_id" value="{item["id"]}">
                  <input type="hidden" name="qty" value="{item["qty"] + 1}">
                  <button class="btn small ghost" type="submit">＋</button>
                </form>
                {form_button("/cart/remove", "删除", name="item_id", value=str(item["id"]),
                             klass="btn small ghost")}
              </div>
            </div>
            {reason}
            <div class="tiny muted">小计 ¥{item["amount_yuan"]}</div>
          </div>
        </div>
        """)
    body = f"""
    {warn}
    {card(esc(cart["shop"]["name"]), "".join(rows))}
    {card("合计", line("商品小计", money(cart["subtotal"]))
           + line("配送费", money(cart["delivery_fee"]))
           + line("合计", money(cart["total"]), total=True)
           + '<p class="tiny muted">数量减到 0 即移除；加入其他店铺前需先结算。已下架或售罄商品不计入合计。</p>'
           + f'<a class="btn block mt8" href="/checkout">去结算（{cart["count"]} 件）</a>')}
    """
    return layout("购物车", body, account=account, active="/cart", flash=flash, tone=tone)


def checkout_page(account: Any, cart: dict[str, Any], addresses: list[dict[str, Any]],
                  *, selected_id: int | None, delivery_type: str, check: dict[str, Any] | None,
                  idempotency_key: str, flash: str | None = None,
                  tone: str = "") -> str:
    """确认订单页：地址与范围校验、配送方式、明细与快照说明。"""
    address_cards = []
    for address in addresses:
        checked = " checked" if selected_id and int(address["id"]) == int(selected_id) else ""
        out = address.get("out_of_range")
        disabled = " disabled" if out else ""
        tone_class = "notice danger" if out else ""
        hint = ""
        if out:
            hint = (f'<div class="tiny" style="color:#b42318">距店铺 '
                    f'{address["distance_km"]:.1f} km，超出配送范围（3.0 km），'
                    f'可选择到店自取</div>')
        elif address.get("detail_incomplete"):
            hint = '<div class="tiny" style="color:#b45309">未填写楼栋门牌，建议补充</div>'
        address_cards.append(f"""
        <label class="{tone_class}" style="display:block;margin-bottom:8px;cursor:pointer">
          <div class="row">
            <input type="radio" name="address_id" value="{address["id"]}"{checked}{disabled}
                   style="width:auto;margin-right:8px" form="submit-form">
            <div class="grow">
              <div><b>{esc(address["contact"])}</b> {esc(address["phone"])}
              {' ' + badge('默认', 'brand') if address["is_default"] else ''}</div>
              <div class="small muted">{esc(address["detail"])}</div>
              {hint}
            </div>
          </div>
        </label>""")
    if not address_cards:
        address_cards = [empty("还没有收货地址，先添加一个吧") +
                        '<div class="center"><a class="btn small" href="/addresses">去添加</a></div>']
    check_line = ""
    if check is not None:
        klass = "danger" if check["out_of_range"] else "ok"
        check_line = notice(check["message"], klass)
    items = "".join(
        line(f'{esc(item["dish_name"])} · {esc(item["spec_name"])} × {item["qty"]}',
             money(int(item["price_cents"]) * int(item["qty"])))
        for item in cart["items"] if item["available"]
    )
    pickup_checked = " checked" if delivery_type == DeliveryType.PICKUP else ""
    delivery_checked = "" if pickup_checked else " checked"
    body = f"""
    {check_line}
    <form method="post" action="/orders" id="submit-form">
      <input type="hidden" name="idempotency_key" value="{esc(idempotency_key)}">
      {card("收货地址", "".join(address_cards),
            extra='<div class="mt8"><a class="small" href="/addresses">管理收货地址</a></div>')}
      {card("配送方式", f'''
        <label class="row" style="margin-bottom:8px">
          <input type="radio" name="delivery_type" value="delivery"{delivery_checked}
                 style="width:auto;margin-right:8px">
          <span>配送到地址（配送费 ¥3.00）</span></label>
        <label class="row">
          <input type="radio" name="delivery_type" value="pickup"{pickup_checked}
                 style="width:auto;margin-right:8px">
          <span>到店自取（免配送费）</span></label>''')}
      {card("商品明细", items
           + line("配送费", money(cart["delivery_fee"]))
           + line("合计", money(cart["total"]), total=True)
           + '<p class="tiny muted">单价为下单时的价格快照，商家之后改价不影响本单。</p>')}
      {card("备注", '<input name="remark" placeholder="口味、餐具等（选填）" maxlength="100">')}
      <button class="btn block" type="submit">提交订单并支付</button>
    </form>
    <p class="tiny muted center mt8">提交后 15 分钟内未支付将自动关闭并释放库存。</p>
    """
    return layout("确认订单", body, account=account, active="/cart", flash=flash, tone=tone)


def pay_page(account: Any, info: dict[str, Any], *, flash: str | None = None,
             tone: str = "", paid_result: dict[str, Any] | None = None) -> str:
    """支付结果页：沙箱标识、倒计时、以回调为准的说明。"""
    order = info["order"]
    paid = info["status"] == "paid" or (paid_result and paid_result.get("result") == "paid")
    head = (badge("支付成功", "ok") if paid else badge("待支付", "warn"))
    body = f"""
    {card("支付结果", f'''
      <div class="row between"><div class="big">{money(info["amount_cents"])}</div>{head}</div>
      <div class="small muted mt8">订单号 {esc(order["order_no"])}<br>
      支付渠道 {esc(info["channel"])} ·
      {'测试环境，不会真实扣款' if info["sandbox"] else '正式渠道'}</div>
      {notice("剩余支付时间 " + str(max(0, info["remaining_seconds"]) // 60) + " 分钟，超时自动关闭订单",
              "warn") if not paid else ""}
      <p class="tiny muted mt8">以支付平台服务端回调为准，页面跳转不代表支付成功。</p>
    ''')}
    {'' if paid else card("沙箱支付", f'''
      <p class="small muted" style="margin-top:0">点击后系统会生成带签名的回调请求，
      走与真实渠道一致的验签、判重与状态变更流程。</p>
      <form method="post" action="/pay/{esc(order["order_no"])}/sandbox">
        <button class="btn block" type="submit">模拟支付 {money(info["amount_cents"])}</button>
      </form>
    ''')}
    <div class="center mt12">
      <a class="btn ghost" href="/orders/{esc(order["order_no"])}">查看订单详情</a>
      <a class="btn ghost" href="/shop">继续点餐</a>
    </div>
    """
    return layout("支付", body, account=account, active="/orders", flash=flash, tone=tone)


def orders_page(account: Any, data: dict[str, Any], *, status: str = "",
                flash: str | None = None, tone: str = "") -> str:
    """订单列表：状态页签 + 订单卡。"""
    tabs = "".join(
        f'<a class="{"on" if str(status) == str(value) else ""}"'
        f' href="/orders?status={esc(value)}">{esc(text)}</a>'
        for value, text in ORDER_TABS
    )
    cards = []
    for order in data["orders"]:
        actions = []
        if order["status"] == OrderStatus.PENDING_PAYMENT:
            actions.append(f'<a class="btn small" href="/pay/{esc(order["order_no"])}">去支付</a>')
            actions.append(form_button(f'/orders/{esc(order["order_no"])}/cancel', "取消订单",
                                       name="reason", value="顾客主动取消"))
        elif order["status"] == OrderStatus.PENDING_ACCEPT:
            actions.append(form_button(f'/orders/{esc(order["order_no"])}/cancel', "取消并退款",
                                       name="reason", value="顾客取消"))
        elif order["status"] in (OrderStatus.PREPARING, OrderStatus.PENDING_DELIVERY):
            actions.append(form_button(f'/orders/{esc(order["order_no"])}/request-cancel',
                                       "申请取消", name="reason", value="顾客申请取消"))
        actions.append(f'<a class="btn small ghost" href="/orders/{esc(order["order_no"])}">'
                       f'查看详情</a>')
        cards.append(f"""
        <div class="order-card">
          <div class="top">
            <div><b>{esc(order["shop_name"])}</b>
              <div class="no">{esc(order["order_no"])} ·
                {esc(local_text(order["created_at"]))}</div>
            </div>
            {status_badge(order["status"])}
          </div>
          <div class="row between">
            <div class="small muted">{order["item_count"]} 件商品</div>
            <div class="big" style="font-size:16px">{money(order["total_cents"])}</div>
          </div>
          <div class="row wrap mt8">{''.join(actions)}</div>
        </div>
        """)
    body = f"""
    <div class="tabs">{tabs}</div>
    {''.join(cards) if cards else card("我的订单", empty("暂时没有订单"))}
    <div class="center small muted">共 {data["total"]} 条 · 第 {data["page"]}/{data["pages"]} 页
      · 列表仅展示近 90 天订单</div>
    """
    return layout("我的订单", body, account=account, active="/orders", flash=flash, tone=tone)


def order_detail_page(account: Any, detail: dict[str, Any], *,
                      flash: str | None = None, tone: str = "") -> str:
    """订单详情：状态、流水、明细、支付、配送与退款。"""
    order = detail["order"]
    item_rows = [
        (f'{esc(row["dish_name"])} · {esc(row["spec_name"])}',
         f'{money(row["unit_price_cents"])} × {row["qty"]}',
         money(row["amount_cents"]))
        for row in detail["items"]
    ]
    events = []
    for entry in detail["ledger"]:
        title = "订单创建" if entry["event"] == "order_created" else str(entry["event"])
        events.append((f"{ORDER_STATUS_LABELS.get(str(entry['to_status']), title)}",
                       f"{local_text(entry['created_at'])} · "
                       f"{ROLE_LABELS.get(str(entry['actor_role']), entry['actor_role'])}"))
    actions = []
    for action in detail["actions"]:
        name = action["action"]
        no = esc(order["order_no"])
        if name == "pay":
            actions.append(f'<a class="btn small" href="/pay/{no}">去支付</a>')
        elif name == "cancel":
            actions.append(form_button(f"/orders/{no}/cancel", action["label"],
                                       name="reason", value="顾客取消"))
        elif name == "request_cancel":
            actions.append(form_button(f"/orders/{no}/request-cancel", action["label"],
                                       name="reason", value="顾客申请取消"))
        elif name == "accept":
            actions.append(form_button(f"/merchant/orders/{no}/accept", "接单"))
        elif name == "reject":
            options = "".join(
                f'<option value="{esc(reason)}">{esc(reason)}</option>'
                for reason in ("缺货", "打烊", "地址超范围", "其他")
            )
            actions.append(
                f'<form class="inline" method="post" action="/merchant/orders/{no}/reject">'
                f'<select name="reason" style="width:auto">{options}</select>'
                f'<button class="btn small danger" type="submit">拒单</button></form>'
            )
        elif name == "serve":
            actions.append(form_button(f"/merchant/orders/{no}/serve", "出餐"))
        elif name == "agree_cancel":
            actions.append(form_button(f"/merchant/orders/{no}/agree-cancel", "同意取消"))
        elif name == "pickup_done":
            actions.append(form_button(f"/merchant/orders/{no}/pickup-done", "顾客已取餐",
                                       klass="btn small ok"))
        elif name == "assign":
            actions.append(f'<a class="btn small" href="/merchant#assign-{no}">指派骑手</a>')
    payment = detail["payment"]
    pay_line = ""
    if payment is not None:
        pay_line = (f'<div class="kv"><dt>支付渠道</dt><dd>{esc(payment["channel"])}'
                    f'{"（测试环境）" if payment["channel"] == "sandbox" else ""}</dd>'
                    f'<dt>渠道交易号</dt><dd class="mono">{esc(payment["channel_txn_no"])}</dd>'
                    f'<dt>支付时间</dt><dd>{esc(local_text(payment["paid_at"]))}</dd></div>')
    refund = detail["refund"]
    refund_html = ""
    if refund is not None:
        refund_html = card("退款", f'''
          <div class="kv">
            <dt>退款单号</dt><dd class="mono">{esc(refund["refund_no"])}</dd>
            <dt>退款金额</dt><dd>{money(refund["amount_cents"])}</dd>
            <dt>状态</dt><dd>{esc(refund["status"])} · {esc(refund["reason"])}</dd>
            {'<dt>失败原因</dt><dd>' + esc(refund["fail_reason"]) + '</dd>'
             if refund["fail_reason"] else ''}
          </div>''')
    delivery = detail["delivery"]
    delivery_html = ""
    if delivery is not None:
        rider = detail["rider"]
        delivery_html = card("配送", f'''
          <div class="kv">
            <dt>配送单号</dt><dd class="mono">{esc(delivery["delivery_no"])}</dd>
            <dt>配送状态</dt><dd>{esc(delivery["status"])}</dd>
            <dt>配送人员</dt><dd>{esc(rider["name"]) if rider else "待分配"}</dd>
            <dt>取餐码</dt><dd class="mono">{esc(delivery["pick_code"])}</dd>
          </div>''')
    body = f"""
    {card(f'订单 {order["order_no"]}', f'''
      <div class="row between">
        <div class="big">{money(order["total_cents"])}</div>
        {status_badge(order["status"])}
      </div>
      <div class="small muted mt8">{esc(order["shop_name"])} ·
      {"到店自取" if order["delivery_type"] == "pickup" else "配送上门"} ·
      下单 {esc(local_text(order["created_at"]))}</div>
      <div class="row wrap mt8">{''.join(actions)}</div>
    ''')}
    {card("进度", timeline(events))}
    {card("商品明细", table(["商品", "单价 × 数量", "金额"], item_rows, numeric=(2,))
           + line("配送费", money(order["delivery_fee_cents"]))
           + line("合计", money(order["total_cents"]), total=True)
           + '<p class="tiny muted">金额为下单时的价格快照。</p>')}
    {card("收货信息", f'''
      <div class="kv"><dt>联系人</dt><dd>{esc(detail["contact"])}</dd>
      <dt>手机号</dt><dd>{esc(detail["phone"])}</dd>
      <dt>地址</dt><dd>{esc(detail["address"])}</dd></div>
      {'' if detail["address_visible"] else
       '<p class="tiny muted">完整地址仅在配送期间对配送人员可见。</p>'}
    ''')}
    {card("支付信息", pay_line or empty("尚未支付"))}
    {delivery_html}
    {refund_html}
    """
    return layout("订单详情", body, account=account, active="/orders", flash=flash, tone=tone)


def addresses_page(account: Any, addresses: list[dict[str, Any]], *,
                   flash: str | None = None, tone: str = "") -> str:
    """收货地址页：默认唯一、上限 10 条、超范围提示。"""
    cards = []
    for address in addresses:
        out = address.get("out_of_range")
        tone_klass = "notice danger" if out else ""
        detail = f'<div class="small muted">{esc(address["detail"])}</div>'
        hint = ""
        if out:
            hint = (f'<div class="tiny" style="color:#b42318">距店铺 '
                    f'{address["distance_km"]:.1f} km，超出配送范围（3.0 km），'
                    f'下单时请选择到店自取</div>')
        elif address.get("detail_incomplete"):
            hint = '<div class="tiny" style="color:#b45309">未填写楼栋门牌，下单前请补充</div>'
        actions = []
        if not address["is_default"]:
            actions.append(form_button("/addresses/default", "设为默认",
                                       name="address_id", value=str(address["id"]),
                                       klass="btn small ghost"))
        actions.append(form_button("/addresses/delete", "删除", name="address_id",
                                   value=str(address["id"]), klass="btn small ghost",
                                   confirm="确认删除该地址？"))
        cards.append(f"""
        <div class="{tone_klass}" style="border-radius:12px">
          <div class="row between">
            <div class="grow">
              <div><b>{esc(address["contact"])}</b> {esc(address["phone"])}
                {' ' + badge('默认', 'brand') if address["is_default"] else ''}</div>
              {detail}{hint}
            </div>
            <div class="row">{''.join(actions)}</div>
          </div>
        </div>""")
    landmarks = "".join(
        f'<option value="{index}">{esc(text)}</option>'
        for index, (text, _dlat, _dlng) in enumerate(LANDMARKS)
    )
    body = f"""
    {card(f'收货地址（{len(addresses)}/10）',
          "".join(cards) if cards else empty("还没有收货地址"))}
    {card("新增地址", f'''
      <form method="post" action="/addresses">
        <label class="field"><span>联系人</span>
          <input name="contact" placeholder="收货人姓名" required></label>
        <label class="field"><span>手机号</span>
          <input name="phone" placeholder="11 位大陆手机号" required></label>
        <label class="field"><span>详细地址</span>
          <input name="detail" placeholder="楼栋、门牌号" required></label>
        <label class="field"><span>大致位置</span>
          <select name="landmark">{landmarks}</select></label>
        <label class="row small"><input type="checkbox" name="is_default" value="1"
          style="width:auto;margin-right:6px">设为默认地址</label>
        <button class="btn block mt8" type="submit">保存地址</button>
      </form>
      <p class="tiny muted">最多保存 10 个地址；默认地址唯一；超出 3 km 配送范围可选择到店自取。</p>
    ''')}
    """
    return layout("收货地址", body, account=account, active="/addresses",
                  flash=flash, tone=tone)


def stat_card_row(cart_count: int, unread: int) -> str:
    """顾客端顶部小指标：购物车件数与未读通知。"""
    return stat_grid([("购物车", f"{cart_count} 件"), ("未读通知", f"{unread} 条")])
