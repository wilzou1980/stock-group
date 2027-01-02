"""W333 交易情况页按交易员分组 + 选股单列 /screen 的验收测试。

功能：把需求单《需求_20270102_交易情况页按交易员分类与选股单列菜单》A-01~A-04
      的骨架断言落成用例：导航四项顺序、/trading 三块按三账户分组、
      /screen 承接选股四块且数值取 ui_data、两页互不串内容、空态写明原因。
      全部用内存里构造的 ui_data 渲染，不读真库、不写磁盘。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED。
副作用：只读 render.py / server.py 模块常量。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup.ui import render, server

AS_OF = "2026-12-31"
RUN_DATE = "2027-01-02"

# 选股四块的标题（A-04）：原 05/06/07/08 完整迁到 /screen
SCREEN_BLOCKS: tuple[str, ...] = (
    "选股结果 · 口径选择",
    "筛选取舍漏斗",
    "A 档清单（可买）",
    "pct_watchlist 观察名单",
)
# 交易情况页三块的标题（A-03）
TRADING_BLOCKS: tuple[str, ...] = ("当天交易情况", "明日交易计划", "历史交易数据")
# /trading 主内容里一个都不许再出现的旧段落词（A-03）
TRADING_FORBIDDEN: tuple[str, ...] = (
    "选股结果",
    "筛选漏斗",
    "A 档清单",
    "观察名单",
    "计划内分批",
    "空态：四张",
    "选股",
)
# 三账户顺序（右长 / 左长 / 右交）
ACCOUNT_ORDER = ["rightlong", "leftlong", "right"]


def _portfolio() -> dict[str, Any]:
    """造按交易日资产报表（三账户均可用快照来源）。

    功能：只填渲染用到的字段（account_id/cash/market/total/source 与 4 只持仓），
          金额全部用整数分。
    参数：无。
    返回：portfolio 报表字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": True,
        "date": AS_OF,
        "accounts": [
            {
                "account_id": "rightlong",
                "trader": "右侧长期持有交易员",
                "cash_cents": 13897241,
                "market_value_cents": 6391200,
                "total_asset_cents": 20288441,
                "source": "snapshot",
                "reason": "",
            },
            {
                "account_id": "leftlong",
                "trader": "左侧长期持有交易员",
                "cash_cents": 81175,
                "market_value_cents": 18953800,
                "total_asset_cents": 19034975,
                "source": "snapshot",
                "reason": "",
            },
            {
                "account_id": "right",
                "trader": "右侧交易员",
                "cash_cents": 19758894,
                "market_value_cents": 0,
                "total_asset_cents": 19758894,
                "source": "snapshot",
                "reason": "",
            },
        ],
        "holdings": [
            {
                "account_id": "rightlong",
                "code": "600941",
                "name": "中国移动",
                "qty": 600,
                "cost_total_cents": 6121836,
                "last_cents": 10652,
                "market_value_cents": 6391200,
                "profit_cents": 269364,
            },
            {
                "account_id": "leftlong",
                "code": "002155",
                "name": "湖南黄金",
                "qty": 3500,
                "cost_total_cents": 6181000,
                "last_cents": 1766,
                "market_value_cents": 6181000,
                "profit_cents": 379760,
            },
        ],
    }


def _trade(
    account_id: str, trade_date: str, code: str, name: str, side: str
) -> dict[str, Any]:
    """造一行成交流水（字段与 sources.read_trades 一致）。

    功能：买入行给 cost_total_cents、卖出行给 net_proceeds_cents，费用拆成
          手续费与印花税两项，供费用合计断言用。
    参数：
        account_id: 账户主键。
        trade_date: 交易日。
        code: 证券代码。
        name: 证券名称。
        side: "买入" 或 "卖出"。
    返回：单行成交字典。
    异常：无。
    副作用：无。
    """
    return {
        "account_id": account_id,
        "trade_date": trade_date,
        "code": code,
        "name": name,
        "side": side,
        "qty": 100,
        "price_raw_cents": 1000,
        "cost_total_cents": 100000 if side == "买入" else None,
        "net_proceeds_cents": None if side == "买入" else 99500,
        "fee_cents": 500,
        "tax_cents": 0,
        "op_type": "买入" if side == "买入" else "止损",
        "reason": "",
        "close_reason": "" if side == "买入" else "跌破颈线",
    }


def _trader_plan(
    trader_id: str,
    trader: str,
    *,
    ok: bool = True,
    error: str = "",
    orders: dict[str, list[dict[str, Any]]] | None = None,
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """造一位交易员的计划产物条目。

    功能：ok=False 时模拟产物未落盘（error 写原因），ok=True 时带上摘要、
          挂单与候选，供 /trading 的明日计划与 /screen 的 A 档清单断言。
    参数：
        trader_id: 账户主键。
        trader: 交易员中文名。
        ok: 产物是否读取成功。
        error: 未落盘/读取失败时的原因串。
        orders: {"sell":[挂单字典], "buy":[挂单字典]}。
        candidates: 候选列表（code/name/tier）。
    返回：交易员条目字典。
    异常：无。
    副作用：无。
    """
    orders = orders or {}
    return {
        "trader_id": trader_id,
        "ok": ok,
        "trader": trader,
        "as_of": AS_OF,
        "error": error,
        "sell_orders": orders.get("sell") or [],
        "buy_orders": orders.get("buy") or [],
        "candidates": candidates or [],
        "summary": {
            "total_asset_cents": 20000000,
            "profit_cum_cents": 288441,
            "profit_day_cents": -20400,
            "cash_cents": 13897241,
            "market_value_cents": 6391200,
            "candidate_count": 0,
        },
    }


def _ui_data() -> dict[str, Any]:
    """造一份完整 ui_data（真实库字段形状的最小样本）。

    功能：三账户资产报表、四行成交、三份交易员产物、screen 分档与漏斗、
          观察名单摘要；数值与 2026-12-31 真实快照同形但不读真库。
    参数：无。
    返回：ui_data 字典。
    异常：无。
    副作用：无。
    """
    return {
        "portfolio": _portfolio(),
        # W346：A 档清单行取全量明细 A 行，替身与候选 600941 同码
        "screen_a": {"ok": True, "rows": [{"code": "600941", "name": "中国移动"}]},
        "holdings": {"ok": True, "rows": []},
        "trades": {
            "ok": True,
            "rows": [
                _trade("rightlong", AS_OF, "601398", "工商银行", "买入"),
                _trade("leftlong", "2026-12-22", "603659", "璞泰来", "卖出"),
                _trade("right", "2026-12-21", "600930", "华电新能", "卖出"),
            ],
        },
        "plans": {
            "ok": True,
            "traders": [
                _trader_plan(
                    "rightlong",
                    "右侧长期持有交易员",
                    orders={"sell": []},
                    candidates=[{"code": "600941", "name": "中国移动", "tier": "A"}],
                ),
                _trader_plan("leftlong", "左侧长期持有交易员"),
                _trader_plan(
                    "right", "右侧交易员", ok=False, error="trader_right_产物未落盘"
                ),
            ],
        },
        "screen": {
            "ok": True,
            "as_of": AS_OF,
            "pool": 4421,
            "main": {"A": 17, "B": 57, "C": 32, "D": 4315, "sum": 4421},
            "east": None,
            "funnel": [
                {
                    "stage": "全池",
                    "in": 4606,
                    "out": 4421,
                    "dropped": 185,
                    "reasons": {"tradable≠1": 185},
                },
                {
                    "stage": "F 四项全过",
                    "in": 4421,
                    "out": 300,
                    "dropped": 4121,
                    "reasons": {},
                },
            ],
        },
        "watchlist": {
            "state": "ok",
            "rows": 1101,
            "as_of": "2026-12-24",
            "error": None,
        },
    }


def _snap(ui: dict[str, Any] | None = None) -> dict[str, Any]:
    """造 render_page 需要的最小快照字典。

    功能：只给 as_of / run_date / ui_data 三个键；不传 ui 时用完整样本。
    参数：
        ui: 可选 ui_data 字典。
    返回：快照字典。
    异常：无。
    副作用：无。
    """
    return {
        "as_of": AS_OF,
        "run_date": RUN_DATE,
        "ui_data": _ui_data() if ui is None else ui,
    }


def _main(page: str) -> str:
    """截出页面主内容区（去掉竖栏导航与弹窗骨架）。

    功能：禁词断言只看主内容，免得把导航「选股」误判成交易页还在放选股内容。
    参数：
        page: 整页 HTML。
    返回：main.page#main 内部 HTML。
    异常：
        AssertionError: 页面缺 main 容器时抛出。
    副作用：无。
    """
    match = re.search(r'<main class="page" id="main">(.*?)</main>', page, re.DOTALL)
    assert match is not None, "页面缺 main 容器"
    return match.group(1)


def test_nav_items_are_four_in_required_order() -> None:
    """导航常量恰好四项；文案按用户 2027-01-02 19:26 下令（持仓情况 / 交易计划 /
    候选股票 / 异常情况），路由不变。"""
    assert render.NAV_ITEMS == (
        ("01", "/", "持仓情况"),
        ("02", "/trading", "交易计划"),
        ("03", "/screen", "候选股票"),
        ("04", "/issues", "异常情况"),
    )


def test_screen_route_registered_in_server_and_builders() -> None:
    """A-02：PAGE_ROUTES 与 _PAGE_BUILDERS 都把 /screen 指向选股页。"""
    assert "/screen" in server.PAGE_ROUTES
    assert render._PAGE_BUILDERS["/screen"] is render._page_screen
    assert render.render_page(_snap(), "/screen").count('class="rail__link"') == 4


def test_unknown_route_still_raises_key_error() -> None:
    """A-02：未注册路径仍抛 KeyError，由 HTTP 层转 404。"""
    with pytest.raises(KeyError):
        render.render_page(_snap(), "/nope")


@pytest.mark.parametrize("route", ["/trading", "/screen"])
def test_rail_marks_current_page_once(route: str) -> None:
    """A-01：四个导航项渲染成四条链接，当前页恰好一个 aria-current。"""
    page = render.render_page(_snap(), route)
    assert page.count('class="rail__link"') == 4
    assert page.count('aria-current="page"') == 1
    current = re.search(
        r'<a class="rail__link" href="([^"]+)" aria-current="page"', page
    )
    assert current is not None and current.group(1) == route


def test_trading_has_only_three_blocks() -> None:
    """A-03：/trading 主内容恰好三块，标题按 当天 / 明日 / 历史 顺序出现。"""
    trading = _main(render.render_page(_snap(), "/trading"))
    anchors = re.findall(r'aria-labelledby="(trade-[a-z]+)"', trading)
    assert anchors == ["trade-today", "trade-plan", "trade-history"]
    positions = [trading.find(title) for title in TRADING_BLOCKS]
    assert all(p >= 0 for p in positions), positions
    assert positions == sorted(positions), "三块标题顺序必须为 当天 → 明日 → 历史"
    assert trading.count('<section class="section"') == 3


def test_trading_excludes_screen_segments() -> None:
    """A-03：/trading 主内容不再出现选股结果、漏斗、A 档、观察名单等旧段落。"""
    trading = _main(render.render_page(_snap(), "/trading"))
    for word in TRADING_FORBIDDEN:
        assert word not in trading, f"/trading 主内容仍出现旧段落词 {word!r}"


@pytest.mark.parametrize(
    ("block", "count"),
    [("today", 3), ("plan", 3), ("history", 3)],
)
def test_trading_blocks_group_by_three_accounts(block: str, count: int) -> None:
    """A-03：每块按三账户各一组，顺序固定为 右长 / 左长 / 右交。"""
    trading = render.render_page(_snap(), "/trading")
    pattern = (
        r'<article class="trader-block" data-account="([a-z]+)" '
        + f'data-block="{block}"'
    )
    cards = re.findall(pattern, trading)
    assert cards == ACCOUNT_ORDER
    assert len(cards) == count
    assert trading.count('class="trader-block"') == 9


def _card(html: str, account_id: str, block: str) -> str:
    """截出某主区块里某账户的整张分组卡。

    功能：按 aria 结构从整页里扣出单个 article，供按账户断言卡内内容，
          避免用 split 误切到相邻卡片。
    参数：
        html: 整页 HTML。
        account_id: 账户主键。
        block: 区块键（today / plan / history）。
    返回：该 article 的 HTML。
    异常：
        AssertionError: 卡片不存在时抛出。
    副作用：无。
    """
    marker = f'data-account="{account_id}" data-block="{block}"'
    start = html.find(marker)
    assert start >= 0, f"找不到 {account_id} 的 {block} 分组卡"
    start = html.rfind("<article", 0, start)
    end = html.find("</article>", start)
    assert start >= 0 and end > start
    return html[start:end]


def test_today_block_fills_real_data_and_empty_states() -> None:
    """A-03：当天块给真实资产与当日成交；无当日成交的账户写原因不补数。"""
    trading = render.render_page(_snap(), "/trading")
    rightlong = _card(trading, "rightlong", "today")
    leftlong = _card(trading, "leftlong", "today")
    right = _card(trading, "right", "today")
    assert "202,884.41" in rightlong, "右长账户总资产应来自 portfolio 报表"
    assert "601398" in rightlong and "工商银行" in rightlong, "当日成交应落在右长分组内"
    assert "600941" in rightlong, "持仓明细应进当天块"
    assert "603659" not in rightlong, "历史成交不得混进当日块的右长分组"
    assert "当日无成交记录" in leftlong, "左长账户当日无成交须写空态"
    assert "当日无成交记录" in right, "右交账户当日无成交须写空态"
    assert "当日无成交记录" not in rightlong, "右长有当日成交不应出空态"


def test_plan_block_uses_orders_and_reports_missing_source() -> None:
    """A-03：明日计划按账户取挂单；产物未落盘的账户写原因。"""
    trading = render.render_page(_snap(), "/trading")
    assert "明日计划暂无数据" in trading
    assert "trader_right_产物未落盘" in trading
    assert "明日无挂单" in trading


def test_history_block_groups_trades_by_account() -> None:
    """A-03：历史块按账户分成三张表，每张只放该账户自己的成交行。"""
    trading = render.render_page(_snap(), "/trading")
    rightlong = _card(trading, "rightlong", "history")
    leftlong = _card(trading, "leftlong", "history")
    right = _card(trading, "right", "history")
    assert "601398" in rightlong and "603659" not in rightlong
    assert "603659" in leftlong and "600930" not in leftlong
    assert "600930" in right and "601398" not in right
    assert "1 笔" in rightlong and "1 笔" in leftlong and "1 笔" in right


def test_screen_has_four_blocks_with_same_numbers() -> None:
    """A-04：/screen 四块齐全，分档/漏斗/观察名单数字与 ui_data 完全一致。"""
    screen = _main(render.render_page(_snap(), "/screen"))
    positions = [screen.find(title) for title in SCREEN_BLOCKS]
    assert all(p >= 0 for p in positions), positions
    assert positions == sorted(positions)
    assert screen.count('<section class="section"') == 4
    assert "main（主口径）" in screen
    assert ">17<" in screen and ">4,315<" in screen and "4,421" in screen
    assert "全池" in screen and ">185<" in screen
    assert "600941" in screen and "中国移动" in screen
    assert "1101" in screen and "2026-12-24" in screen


def test_screen_excludes_trading_blocks_and_shows_empty_states() -> None:
    """A-02/A-04：/screen 不含交易三块；产物缺失时四块仍齐并写明未落盘原因。"""
    screen = _main(render.render_page(_snap(), "/screen"))
    for title in TRADING_BLOCKS:
        assert title not in screen, f"/screen 不应出现交易情况块 {title!r}"
    empty = _main(render.render_page(_snap({"portfolio": _portfolio()}), "/screen"))
    assert empty.count('<section class="section"') == 4
    assert "当日 screen 产物未落盘" in empty
    assert "观察名单暂无数据" in empty
    assert "暂无" in empty or "未落盘" in empty


def test_two_pages_have_no_pagehead_or_footline() -> None:
    """W338：/trading 与 /screen 正文顶部 .pagehead 与页脚说明整块删除。

    功能：用户 2027-01-02 15:02/15:04 要求删掉两页正文顶部的三行说明
          （kicker / h1 / dek）与页脚说明；只留区块内容，顶栏的数据日短标签
          与页面标题保留。断言两页主内容不含 pagehead、不含对话框外的
          说明原文，同时三块 / 四块与 9 张 trader-block 仍在。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无（只用内存构造 ui_data 渲染）。
    """
    trading_page = render.render_page(_snap(), "/trading")
    trading = _main(trading_page)
    for gone in (
        "pagehead",
        "跑批日",
        "当天交易 · 明日计划 · 历史成交",
        "按交易员分组：当天成交与持仓",
        "没有来源的账户如实空态",
        "数据来源：持仓快照",
        "缺失显示「—」",
    ):
        assert gone not in trading, f"/trading 正文仍出现已删文字 {gone!r}"
    for title in TRADING_BLOCKS:
        assert title in trading, f"/trading 缺区块标题 {title!r}"
    assert trading.count('class="trader-block"') == 9
    assert "数据日" in trading_page, "顶栏数据日短标签应保留"
    assert "交易计划" in trading_page

    screen_page = render.render_page(_snap(), "/screen")
    screen = _main(screen_page)
    for gone in (
        "pagehead",
        "跑批日",
        "选股结果 · 筛选漏斗 · 观察名单",
        "选股分档、逐层剔除",
        "数据来源：当日选股产物",
        "两口径并列不可相加",
    ):
        assert gone not in screen, f"/screen 正文仍出现已删文字 {gone!r}"
    for title in SCREEN_BLOCKS:
        assert title in screen, f"/screen 缺区块标题 {title!r}"
    assert screen.count('<section class="section"') == 4
    assert ">17<" in screen and ">4,315<" in screen
    assert "数据日" in screen_page, "顶栏数据日短标签应保留"
    assert "候选股票" in screen_page
