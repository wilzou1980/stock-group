"""W 菜单改字与持仓总览 KPI 改造的守门用例（用户 2027-01-02 19:26 下令）。

功能：把两条用户口径钉成回归——
      ① 导航四项文案改为 持仓情况 / 交易计划 / 候选股票 / 异常情况，
         四页顶栏标题同步，路由不变；
      ② 交易员持仓总览改为 资产总额（元）独立一行 + 持仓总额（元）/
         现金（元）/ 持仓浮盈亏（元）三列；持仓浮盈亏从卡头小字挪进 KPI，
         卡头只留只数；任一持仓缺浮盈亏时显示「—」，不拿 0 或部分和顶替。

边界：
    - 纯函数用例用构造的快照，不碰库、不写盘；
    - 只读静态文件（page-fixes.css / portfolio-date.js）做结构对齐守卫；
    - 不写 data/ 下任何文件，不改真实库。

异常：
    任一口径被破坏即 AssertionError，消息里带实际 HTML 或 CSS。

副作用：
    无。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stockgroup.ui import render

ROOT = Path(__file__).resolve().parents[2]
CSS = ROOT / "stockgroup" / "ui" / "static" / "page-fixes.css"
JS = ROOT / "stockgroup" / "ui" / "static" / "portfolio-date.js"

# 用户 2027-01-02 19:26 下令的导航四项（顺序与路由保持原样）
NAV_LABELS: tuple[tuple[str, str, str], ...] = (
    ("01", "/", "持仓情况"),
    ("02", "/trading", "交易计划"),
    ("03", "/screen", "候选股票"),
    ("04", "/issues", "异常情况"),
)

# 四个 KPI 标签（逐字，含单位）
KPI_LABELS: tuple[str, ...] = (
    "资产总额（元）",
    "持仓总额（元）",
    "现金（元）",
    "持仓浮盈亏（元）",
)


def _row(profit_cents: Any) -> dict[str, Any]:
    """造一行只带 profit_cents 的明细（_profit_cell 只认这一个字段）。"""
    return {"profit_cents": profit_cents}


def test_nav_labels_are_the_four_new_names() -> None:
    """导航四项文案逐字等于新口径，路由与编号不变。"""
    assert render.NAV_ITEMS == NAV_LABELS


def test_page_titles_follow_new_nav_labels() -> None:
    """四页顶栏标题（_shell 的 title）与导航新文案一致。"""
    snap = {
        "as_of": "2026-12-31",
        "run_date": "2027-01-02",
        "ui_data": {},
        "bar": {"ok": True, "kinds": [], "total_rows": 100, "error": None},
        "progress": {
            "ok": True,
            "state": "IDLE",
            "lock_held": False,
            "stalled": False,
            "run_date": "2027-01-02",
            "error": None,
            "progress": None,
        },
        "caliber": {"ok": True, "rows": [], "error": None},
        "gaps": {"ok": True, "dates": [], "dir": "", "error": None},
    }
    for _num, route, label in NAV_LABELS:
        page = render.render_page(snap, route)
        assert f"<title>{label} · stockgroup</title>" in page, route
        assert f'class="topbar__title">{label}<' in page, route


def test_kpis_renders_four_labelled_values() -> None:
    """四 KPI：资产总额（元）独占一行，下面三列；标签逐字带（元）。"""
    html = render._kpis(
        '<span class="num">1,000.00</span>',
        '<span class="num">800.00</span>',
        '<span class="num">200.00</span>',
        '<span class="num up">+50.00</span>',
    )
    for label in KPI_LABELS:
        assert f">{label}<" in html, f"缺标签 {label}"
    assert html.count('class="kpi kpi--lead"') == 1
    assert html.count('class="kpi-row"') == 1
    assert html.count('class="kpi-small"') == 3
    assert html.count('class="kpi-row"') == 1
    # 资产总额在 kpi--lead 内，其余三项在 kpi-row 内
    lead = html.split("</p>")[0]
    assert "资产总额（元）" in lead
    row = html.split('class="kpi-row"')[1]
    for label in ("持仓总额（元）", "现金（元）", "持仓浮盈亏（元）"):
        assert label in row, f"{label} 应在三列行内"


def test_profit_cell_sums_and_colors() -> None:
    """浮盈亏合计：正 + 红、负 − 绿、0 正文色。"""
    up = render._profit_cell([_row(120_00), _row(30_00)])
    assert up == '<span class="num up">+150.00</span>', up
    down = render._profit_cell([_row(-120_00)])
    assert down == '<span class="num down">−120.00</span>', down
    zero = render._profit_cell([_row(0)])
    assert zero == '<span class="num">0.00</span>', zero


def test_profit_cell_dash_when_any_row_missing() -> None:
    """任一行缺浮盈亏（None）时整项「—」，不拿部分和或 0 顶替。"""
    assert render._profit_cell([_row(120_00), _row(None)]) == "—"
    assert render._profit_cell([_row(None)]) == "—"


def test_card_meta_only_counts() -> None:
    """卡头小字只剩「N 只」，不再带浮盈亏金额。"""
    assert render._card_meta([_row(100), _row(200)]) == (
        '<span class="card__meta-text">2 只</span>'
    )
    assert render._card_meta([]) == '<span class="card__meta-text">0 只</span>'


def test_card_header_has_no_profit_text() -> None:
    """整张卡里「浮盈亏」只在 KPI 标签出现一次，卡头不再出现。"""
    html = render._holdings_card(
        account_id="x",
        title="测试交易员",
        badge_html="",
        meta=render._card_meta([_row(100)]),
        total='<span class="num">1,000.00</span>',
        market='<span class="num">800.00</span>',
        cash='<span class="num">200.00</span>',
        profit=render._profit_cell([_row(100)]),
        body_html="",
        note="",
    )
    head = html.split("</header>")[0]
    assert "浮盈亏" not in head, f"卡头不应再出现浮盈亏：{head}"
    assert html.count("持仓浮盈亏（元）") == 1


def test_css_kpi_row_is_three_columns() -> None:
    """CSS：三列次数字行（kpi-row）用 repeat(3, …)，旧 kpi-pair 已移除。"""
    css = CSS.read_text(encoding="utf-8")
    assert ".kpi-pair" not in css, "旧的 kpi-pair 必须移除"
    assert ".kpi-row" in css
    block = css.split(".kpi-row {")[1].split("}")[0]
    assert "repeat(3, minmax(0, 1fr))" in block, block


def test_js_kpi_structure_matches_server() -> None:
    """JS 与服务端同构：四标签、kpi-row、profitSum 缺值返回 null、卡头只数。"""
    js = JS.read_text(encoding="utf-8")
    for label in KPI_LABELS:
        assert label in js, f"JS 缺标签 {label}"
    assert "kpi-pair" not in js, "JS 仍引用旧 kpi-pair"
    assert 'el("div", "kpi-row")' in js
    assert "function profitSum(" in js
    assert "return null;" in js
    # cardMeta 不再拼「浮盈亏」
    card_meta = js.split("function cardMeta(")[1].split("\n  }\n")[0]
    assert "浮盈亏" not in card_meta, f"cardMeta 仍输出浮盈亏：{card_meta}"
    assert 'count + " 只"' in card_meta
