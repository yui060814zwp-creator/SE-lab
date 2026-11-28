"""页面骨架与可复用组件：顶部栏、导航、卡片、状态标签、表格、时间线。

所有动态内容都经过 html.escape，避免店名、备注、地址等用户输入破坏页面结构
（也是 REQ-017「接口错误信息不含内部信息」在表现层的对应要求）。
"""

from __future__ import annotations

import html
from collections.abc import Iterable, Sequence
from typing import Any

from domain.enums import ORDER_STATUS_LABELS, ORDER_STATUS_TONE, ROLE_LABELS
from domain.money import yuan

ROLE_NAV: dict[str, list[tuple[str, str]]] = {
    "customer": [
        ("/shop", "去点餐"),
        ("/cart", "购物车"),
        ("/orders", "我的订单"),
        ("/addresses", "收货地址"),
    ],
    "merchant": [
        ("/merchant", "接单工作台"),
        ("/merchant/menu", "菜品与规格"),
        ("/merchant/stats", "经营统计"),
        ("/logs", "操作日志"),
    ],
    "rider": [
        ("/rider", "抢单池与任务"),
        ("/rider/tasks", "我的配送"),
    ],
    "admin": [
        ("/admin", "平台总览"),
        ("/admin/accounts", "账号管理"),
        ("/logs", "日志审计"),
    ],
}


def esc(value: Any) -> str:
    """转义为安全的 HTML 文本。"""
    return html.escape("" if value is None else str(value), quote=True)


def money(cents: int | None) -> str:
    """分转"¥18.00"。"""
    return f"¥{yuan(int(cents or 0))}"


def label_of_status(status: str) -> str:
    """订单状态中文名。"""
    return ORDER_STATUS_LABELS.get(str(status), str(status))


def badge(text: str, tone: str = "muted") -> str:
    """状态标签。"""
    return f'<span class="badge {esc(tone)}">{esc(text)}</span>'


def status_badge(status: str) -> str:
    """订单状态标签，配色按状态语义固定。"""
    return badge(label_of_status(status), ORDER_STATUS_TONE.get(str(status), "muted"))


def notice(text: str | None, tone: str = "") -> str:
    """提示条，用于操作结果与异常态。"""
    if not text:
        return ""
    return f'<div class="notice {esc(tone)}">{esc(text)}</div>'


def nav(role: str, active: str) -> str:
    """角色导航。"""
    items = ROLE_NAV.get(str(role), [])
    links = []
    for href, text in items:
        klass = "active" if href == active else ""
        links.append(f'<a class="{klass}" href="{esc(href)}">{esc(text)}</a>')
    if not links:
        return ""
    return '<div class="nav">' + "".join(links) + "</div>"


def layout(title: str, body: str, *, account: Any = None, active: str = "",
           wide: bool = False, flash: str | None = None,
           tone: str = "") -> str:
    """完整页面：顶部栏 + 导航 + 提示 + 内容。"""
    who = ""
    nav_html = ""
    if account is not None:
        who = (
            f'<div class="who"><b>{esc(account.name)}</b> · '
            f'{esc(ROLE_LABELS.get(str(account.role), account.role))}<br>'
            f'<a href="/logout">退出登录</a></div>'
        )
        nav_html = nav(account.role, active)
    app_class = "app wide" if wide else "app"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · 校园食刻</title>
<link rel="stylesheet" href="/static/app.css">
</head>
<body>
<div class="{app_class}">
  <div class="topbar">
    <div class="brand">校园<span>食刻</span></div>
    {who}
  </div>
  {nav_html}
  {notice(flash, tone)}
  {body}
  <div class="footer">校园食刻 · 校园及周边外卖点餐与配送系统 · 软件工程实验三实现</div>
</div>
</body>
</html>"""


def card(title: str, body: str, *, sub: str = "", extra: str = "") -> str:
    """白底卡片容器。"""
    head = ""
    if title:
        head = f'<h2>{esc(title)}'
        if sub:
            head += f' <span class="sub">{esc(sub)}</span>'
        head += "</h2>"
    return f'<div class="card">{head}{body}{extra}</div>'


def stat(label: str, value: str, hint: str = "") -> str:
    """单个指标卡。"""
    tail = f' <small>{esc(hint)}</small>' if hint else ""
    return f'<div class="stat"><div class="k">{esc(label)}</div>' \
           f'<div class="v">{esc(value)}{tail}</div></div>'


def stat_grid(items: Sequence[tuple[Any, ...]], columns: int = 2) -> str:
    """指标网格；每项可以是（标题, 值）或（标题, 值, 提示）。"""
    klass = "stat-grid four" if columns == 4 else "stat-grid"
    cells = []
    for item in items:
        if len(item) >= 3:
            cells.append(stat(str(item[0]), str(item[1]), str(item[2])))
        else:
            cells.append(stat(str(item[0]), str(item[1])))
    return f'<div class="{klass}">{"".join(cells)}</div>'


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]],
          numeric: Sequence[int] = ()) -> str:
    """数据表；numeric 指定右对齐的列下标。"""
    head = "".join(
        f'<th class="num">{esc(text)}</th>' if index in numeric else f"<th>{esc(text)}</th>"
        for index, text in enumerate(headers)
    )
    body = []
    for row in rows:
        cells = []
        for index, value in enumerate(row):
            klass = ' class="num"' if index in numeric else ""
            cells.append(f"<td{klass}>{value}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        f'<table class="data"><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table>'
    )


def empty(text: str) -> str:
    """空状态。"""
    return f'<div class="empty">{esc(text)}</div>'


def timeline(items: Iterable[tuple[str, str]]) -> str:
    """时间线：每项为（标题, 说明）。"""
    rows = "".join(
        f'<li><div class="t">{esc(title)}</div><div class="d">{esc(detail)}</div></li>'
        for title, detail in items
    )
    return f'<ul class="timeline">{rows}</ul>'


def line(label: str, value: str, total: bool = False) -> str:
    """金额或信息行。"""
    klass = "line total" if total else "line"
    return f'<div class="{klass}"><span>{esc(label)}</span><span>{value}</span></div>'


def bars(items: Sequence[dict[str, Any]]) -> str:
    """柱状图：items 含 day 与 amount_cents。"""
    peak = max([int(item["amount_cents"]) for item in items] + [1])
    cells = []
    for item in items:
        height = max(3, int(int(item["amount_cents"]) / peak * 82))
        cells.append(
            f'<div class="bar" title="¥{yuan(int(item["amount_cents"]))}">'
            f'<b style="height:{height}px"></b><i>{esc(item["day"])}</i></div>'
        )
    return '<div class="bars">' + "".join(cells) + "</div>"


def form_button(action: str, label: str, *, name: str = "", value: str = "",
                klass: str = "btn small", confirm: str = "") -> str:
    """内联 POST 按钮。"""
    hidden = ""
    if name:
        hidden = f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'
    confirm_attr = f' onsubmit="return confirm(\'{confirm}\')"' if confirm else ""
    return (
        f'<form class="inline" method="post" action="{esc(action)}"{confirm_attr}>'
        f'{hidden}<button class="{esc(klass)}" type="submit">{esc(label)}</button></form>'
    )
