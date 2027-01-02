"""W344 页面删除解释来源文字的验收测试。

功能：把需求单《需求_20270102_页面删除解释来源文字》A-01~A-05 落成用例：
      四页可见文本不含来源/表/产物解释字样、四页不输出 caption、空态保留简短
      事实标题与计数、/issues 页脚整块删除、其余页面结构与数字不变。
      全部用内存里构造的快照渲染，不读真库、不写磁盘。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED。
副作用：只读 render.py 模块常量。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup.ui import render

AS_OF = "2026-12-31"
RUN_DATE = "2027-01-02"
ROUTES: tuple[str, ...] = ("/", "/trading", "/screen", "/issues")
BANNED: tuple[str, ...] = (
    "来源：",
    "取自",
    "候选来自",
    "口径数据源",
    "缺口语义",
    "跨日比较",
    "本区块只列出文件清单",
    "不解析其中缺口明细",
    "按原样不升级为 A 档清单",
    "表不存在",
    "未建对应表",
    "screen_<",
    "trader_<",
    "equity_curve",
    "建议买入价",
)
CAPTION_RE = re.compile(r"<caption[^>]*>(.*?)</caption>", re.DOTALL | re.IGNORECASE)


def _portfolio() -> dict[str, Any]:
    """造一份三账户资产报表。

    功能：只填渲染用到的字段，金额为整数分，三账户均可用快照来源。
    参数：无。
    返回：portfolio 报表字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": True,
        "date": AS_OF,
        "available_dates": [AS_OF],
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


def _trade(account_id: str, trade_date: str, code: str, name: str) -> dict[str, Any]:
    """造一行成交记录。

    功能：字段形状与 read_trades() 一致，金额整数分，仅供表格渲染。
    参数：
        account_id: 账户主键。
        trade_date: 成交日期。
        code: 证券代码。
        name: 证券名称。
    返回：成交记录字典。
    异常：无。
    副作用：无。
    """
    return {
        "account_id": account_id,
        "trade_date": trade_date,
        "code": code,
        "name": name,
        "side": "买入",
        "qty": 100,
        "price_raw_cents": 1020,
        "cost_total_cents": 102000,
        "net_proceeds_cents": 0,
        "fee_cents": 30,
        "tax_cents": 0,
        "op_type": "买入",
        "close_reason": None,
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

    功能：ok=False 模拟产物未落盘，ok=True 给摘要、挂单与候选。
    参数：
        trader_id: 账户主键。
        trader: 交易员中文名。
        ok: 产物是否读取成功。
        error: 读取失败原因。
        orders: {"sell": [...], "buy": [...]}。
        candidates: 候选列表（code/name/tier/structure_line_cents）。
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


def _order(code: str, name: str, qty: int, price: str) -> dict[str, Any]:
    """造一条次日挂单。

    功能：给 /trading 明日计划表渲染一行（卖出挂单）。
    参数：
        code: 证券代码。
        name: 证券名称。
        qty: 股数。
        price: 挂单价（字符串）。
    返回：挂单字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "name": name,
        "qty": qty,
        "price": price,
        "exec_date": AS_OF,
        "reason": "止盈",
    }


def _ui_data() -> dict[str, Any]:
    """造一份覆盖四页全部数据块的 ui_data。

    功能：三账户报表、成交、三份交易员产物（含 A 档候选与结构线价）、
          screen 分档与漏斗与 m1_mode、观察名单、gate 明细。
    参数：无。
    返回：ui_data 字典。
    异常：无。
    副作用：无。
    """
    return {
        "portfolio": _portfolio(),
        # W346：A 档清单行改取全量明细 A 行；这里用同一只 600941 作替身
        "screen_a": {"ok": True, "rows": [{"code": "600941", "name": "中国移动"}]},
        "accounts": {"rows": []},
        "holdings": {"ok": True, "rows": []},
        "trades": {
            "ok": True,
            "rows": [
                _trade("rightlong", AS_OF, "601398", "工商银行"),
                _trade("leftlong", "2026-12-22", "603659", "璞泰来"),
            ],
        },
        "plans": {
            "ok": True,
            "traders": [
                _trader_plan(
                    "rightlong",
                    "右侧长期持有交易员",
                    orders={"sell": [_order("600941", "中国移动", 200, "110.00")]},
                    candidates=[
                        {
                            "code": "600941",
                            "name": "中国移动",
                            "tier": "A",
                            "structure_line_cents": 18812,
                        }
                    ],
                ),
                _trader_plan("leftlong", "左侧长期持有交易员"),
                _trader_plan(
                    "right",
                    "右侧交易员",
                    ok=False,
                    error="trader_right_产物未落盘",
                ),
            ],
        },
        "screen": {
            "ok": True,
            "as_of": AS_OF,
            "pool": 4421,
            "main": {"A": 17, "B": 57, "C": 32, "D": 4315, "sum": 4421},
            "east": {"A": 9, "B": 40, "C": 60, "D": 4312, "sum": 4421},
            "funnel": [
                {
                    "stage": "全池（含 ST 与退市整理）→ 可交易池",
                    "in": 4606,
                    "out": 4421,
                    "dropped": 185,
                    "reasons": {"tradable ≠ 1": 185},
                },
                {
                    "stage": "F 四项全过",
                    "in": 4421,
                    "out": 300,
                    "dropped": 4121,
                    "reasons": {},
                },
            ],
            "m1_mode": {
                "full": 3965,
                "lite": 35,
                "none": 422,
                "none_no_source": 12,
                "none_suspended": 3,
            },
        },
        "watchlist": {
            "state": "ok",
            "rows": 1101,
            "as_of": "2026-12-24",
            "error": None,
        },
        "gates": {
            "as_of": AS_OF,
            "generated_at": "2027-01-02T20:05:00Z",
            "items": [
                {
                    "key": "team_equations",
                    "label": "团队四式",
                    "stage": "全轮校验",
                    "status": "PASS",
                    "blocks_downstream": False,
                    "message": "三账户自洽",
                },
                {
                    "key": "funnel",
                    "label": "漏斗闭合",
                    "stage": "选股",
                    "status": "DEFERRED",
                    "blocks_downstream": False,
                    "message": "未跑到",
                },
            ],
        },
    }


def _snap() -> dict[str, Any]:
    """造 render_page 需要的最小快照。

    功能：含 as_of / run_date / ui_data 及 /issues 需要的 bar / progress /
          caliber / gaps 键。
    参数：无。
    返回：快照字典。
    异常：无。
    副作用：无。
    """
    return {
        "as_of": AS_OF,
        "run_date": RUN_DATE,
        "ui_data": _ui_data(),
        "bar": {"ok": True, "kinds": [], "total_rows": 100, "error": None},
        "progress": {
            "ok": True,
            "state": "IDLE",
            "lock_held": False,
            "stalled": False,
            "run_date": RUN_DATE,
            "error": None,
            "progress": None,
        },
        "caliber": {
            "ok": True,
            "rows": [
                {
                    "effective_date": "2026-12-03",
                    "item": "m1_20d_source",
                    "value": "wind_primary_east_fallback",
                    "affected_count": 14,
                    "reason": "换源日",
                }
            ],
            "error": None,
        },
        "gaps": {
            "ok": True,
            "dates": ["20261230", "20261231"],
            "dir": "",
            "error": None,
        },
    }


def _visible_text(page: str) -> str:
    """把整页 HTML 去标签成可见文本。

    功能：去掉 script 块与全部标签，合并空白，供禁用词计数。
    参数：
        page: 整页 HTML。
    返回：可见文本字符串。
    异常：无。
    副作用：无。
    """
    text = re.sub(r"<script.*?</script>", "", page, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def test_four_pages_have_no_source_explanation_text() -> None:
    """A-01：四页可见文本不含来源/表/产物解释字样，计数为 0。"""
    snap = _snap()
    for route in ROUTES:
        text = _visible_text(render.render_page(snap, route))
        hits = {word: text.count(word) for word in BANNED if word in text}
        assert hits == {}, f"{route} 仍含来源解释文字：{hits}"


def test_four_pages_output_no_caption_tag() -> None:
    """A-02：四页都不输出 caption 标签（含 sr-only），表头数字仍在。"""
    snap = _snap()
    for route in ROUTES:
        page = render.render_page(snap, route)
        assert CAPTION_RE.search(page) is None, f"{route} 仍输出 caption"
        assert "<caption" not in page, f"{route} 仍输出 caption"
    screen = render.render_page(snap, "/screen")
    for header in ("口径", "层", "进", "出", "剔除", "成因", "结构线价（元）"):
        assert header in screen, f"/screen 缺表头 {header}"
    for value in (
        "4,421",
        "4,315",
        "4,606",
        "185",
        "main（主口径）",
        "east（东财口径）",
    ):
        assert value in screen, f"/screen 缺数字 {value}"


def test_data_table_drops_caption_even_when_passed() -> None:
    """A-02：_data_table 即使收到 caption 也不输出 caption 标签。"""
    html = render._data_table("来源：x 表", ("列",), ["<tr><td>1</td></tr>"])
    assert "<caption" not in html
    assert "来源：" not in html
    assert "<th" in html and "<td>1</td>" in html


def test_empty_states_keep_fact_title_and_counts_without_source_reason() -> None:
    """A-03：空态保留简短事实标题与计数，不出现来源解释。"""
    snap = _snap()
    ui = snap["ui_data"]
    ui["screen"]["ok"] = False
    ui["screen_a"] = {"ok": True, "rows": []}
    ui["watchlist"] = {
        "state": "missing",
        "error": "no such table: valuation_watchlist",
    }
    for trader in ui["plans"]["traders"]:
        if trader["trader_id"] == "rightlong":
            trader["ok"] = False
            trader["error"] = "trader_rightlong_产物未落盘"
        trader["candidates"] = []
    trading = render.render_page(snap, "/trading")
    assert "明日计划暂无数据" in trading
    assert "原因：trader_rightlong_产物未落盘" in trading
    assert "。。" not in trading
    screen = render.render_page(snap, "/screen")
    assert "当日没有 A 档标的" in screen
    for line in (
        "右侧长期持有交易员 0 只",
        "左侧长期持有交易员 0 只",
        "右侧交易员 0 只",
    ):
        assert line in screen, f"/screen 空态缺候选计数 {line}"
    assert "观察名单暂无数据" in screen
    assert "no such table: valuation_watchlist" in screen
    assert "原因：" in screen


def test_screen_candidates_structure_line_and_empty_counts() -> None:
    """A-03/A-04（W346 改口径后）：行取全量明细 A 行、价格按 code 匹配；空明细行给计数空态。"""
    snap = _snap()
    screen = render.render_page(snap, "/screen")
    assert "188.12" in screen
    assert "600941" in screen
    assert "建议买入价" not in screen
    ui = snap["ui_data"]
    ui["plans"]["traders"][0]["candidates"] = [
        {
            "code": "600941",
            "name": "中国移动",
            "tier": "A",
            "structure_line_cents": None,
        },
        {"code": "300658", "name": "延江股份", "tier": "", "structure_line_cents": 0},
    ]
    page = render.render_page(snap, "/screen")
    assert "600941" in page
    assert "300658" not in page
    assert "0.00" not in page
    assert "—" in page
    ui["screen_a"] = {"ok": True, "rows": []}
    ui["plans"]["traders"][0]["candidates"] = []
    empty_page = render.render_page(snap, "/screen")
    assert "当日没有 A 档标的" in empty_page
    assert "右侧长期持有交易员 0 只" in empty_page


def test_issues_footline_removed_and_structure_kept() -> None:
    """A-04：/issues 页脚整块删除，五个区块标题、编号、数据日/跑批日仍在。"""
    snap = _snap()
    page = render.render_page(snap, "/issues")
    assert 'class="pagefoot"' not in page
    assert "<footer" not in page
    for text in (
        "阻断项",
        "数据层八项断言",
        "m1_mode 三段划分",
        "口径沿革与断点",
        "数据缺口（gaps）",
        "数据日 2026-12-31",
        "跑批日 2027-01-02",
    ):
        assert text in page, f"/issues 缺 {text}"
    assert page.count('class="rail__link"') == 4
    assert page.count('aria-current="page"') == 1


def test_home_and_trading_structure_kept() -> None:
    """A-04：首页与交易页结构不变，导航四项、三账户分组仍在。"""
    snap = _snap()
    home = render.render_page(snap, "/")
    trading = render.render_page(snap, "/trading")
    for route, page in (("/", home), ("/trading", trading)):
        assert page.count('class="rail__link"') == 4, route
        assert page.count('aria-current="page"') == 1, route
    for text in ("持仓情况", "右侧长期持有交易员", "左侧长期持有交易员"):
        assert text in home, f"首页缺 {text}"
    for text in (
        "当天交易情况",
        "明日交易计划",
        "历史交易数据",
        "右侧长期持有交易员",
        "左侧长期持有交易员",
        "右侧交易员",
        "结构线价",
    ):
        if text == "结构线价":
            assert text not in trading
        else:
            assert text in trading, f"/trading 缺 {text}"


def test_gates_and_funnel_empty_states_use_fact_titles() -> None:
    """A-03：门禁与漏斗空态只用事实标题，不写来源解释。"""
    snap = _snap()
    ui = snap["ui_data"]
    ui["gates"] = {"as_of": AS_OF, "error": "当日没有 gates 产物", "items": []}
    ui["screen"]["funnel"] = []
    issues = render.render_page(snap, "/issues")
    assert "当日门禁明细未落盘" in issues
    assert "当日没有 gates 产物" in issues
    assert "gates_<" not in issues
    screen = render.render_page(snap, "/screen")
    assert "当日无逐层剔除明细" in screen
    assert "无 funnel 键" not in screen


def test_screen_without_funnel_uses_short_fact_title() -> None:
    """A-03：screen 产物缺失漏斗键时给简短事实标题，不写产物文件名。"""
    snap = _snap()
    ui = snap["ui_data"]
    del ui["screen"]["funnel"]
    screen = render.render_page(snap, "/screen")
    assert "不含逐层剔除明细" in screen
    assert "funnel 键" not in screen
