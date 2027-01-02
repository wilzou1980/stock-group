"""界面数据块渲染测试：整数分转元、空态、门禁三值、过滤与着色。

覆盖 render.py 里读 ui_data 的块级函数，不启动服务、不碰真实库与产物。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup.ui.render import (
    _ban_block,
    _curve_block,
    _funnel_block,
    _gates_block,
    _holdings_table,
    _mode_block,
    _plans_conclusion,
    _screen_candidates,
    _screen_counts,
    _trades_table,
)

PRICE_DATE = "2026-12-11"


def _holding(code: str, profit: int, name: str = "样本") -> dict[str, object]:
    """造一行持仓读取结果（字段与 sources.read_holdings_detail 一致）。

    功能：只填渲染用到的字段，金额全部用整数分。
    参数：
        code: 证券代码。
        profit: 浮动盈亏（整数分，可为负）。
        name: 证券名称。
    返回：单行字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "name": name,
        "account_id": "rightlong",
        "account_name": "右侧长期持有",
        "trader": None,
        "qty": 3500,
        "cost_total_cents": 5801240,
        "cost_px_cents": 1657,
        "stop_price_cents": 1500,
        "neckline_cents": 1700,
        "buy_date": "2026-12-08",
        "last_cents": 1756,
        "market_value_cents": 6146000,
        "profit_cents": profit,
    }


def test_holdings_table_cents_to_yuan_and_sign_color() -> None:
    """持仓表把整数分渲染成元，浮盈亏正红负绿。

    功能：正数走 .up、负数走 .down，金额带千分位两位小数。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "holdings": {
            "rows": [_holding("002155", 344760), _holding("600036", -12345)],
            "price_date": PRICE_DATE,
        }
    }
    html = _holdings_table(ui)
    assert "61,460.00" in html  # 市值 6,146,000 分
    assert "3,447.60" in html  # 浮盈 344,760 分
    assert '<td class="is-num up">3,447.60</td>' in html
    assert '<td class="is-num down">-123.45</td>' in html
    assert f"价格日 {PRICE_DATE}" not in html
    assert "来源：" not in html


def test_holdings_table_empty_returns_empty_string() -> None:
    """无持仓行时返回空串，由调用方给空态，不输出半截表格。

    功能：rows 为空即不渲染表格。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    assert _holdings_table({"holdings": {"rows": []}}) == ""
    assert _holdings_table({}) == ""


def test_curve_block_without_series_says_not_stored() -> None:
    """没有净值序列时如实写未落库，且明确不画点。

    功能：equity.ok=False 时只出空态文案。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    html = _curve_block({"equity": {"ok": False, "error": "净值序列尚未落库"}})
    assert "净值序列尚未落库" in html
    assert "不画任何点" in html
    assert "<svg" not in html


def test_curve_block_with_points_renders_rows() -> None:
    """有净值序列时逐日渲染总资产与净值百分比。

    功能：ok=True 且 points 非空时出表格。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    html = _curve_block(
        {
            "equity": {
                "ok": True,
                "points": [
                    {
                        "date": "2026-12-11",
                        "total_asset_cents": 20000000,
                        "nav_pct": "0.00",
                    },
                ],
            }
        }
    )
    assert "200,000.00" in html
    assert "2026-12-11" in html


def test_gates_block_three_status_colors() -> None:
    """门禁三值分别着色：PASS 绿、FAIL 红、DEFERRED 灰且标「未复核」。

    功能：钉住三值映射与 blocks_downstream 的显眼程度。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "gates": {
            "ok": True,
            "as_of": PRICE_DATE,
            "generated_at": "2026-12-11T19:55:00Z",
            "items": [
                {
                    "key": "k1",
                    "label": "团队四式",
                    "status": "PASS",
                    "message": "ok",
                    "blocks_downstream": False,
                    "stage": "gate",
                },
                {
                    "key": "k2",
                    "label": "漏斗闭合",
                    "status": "FAIL",
                    "message": "差 3 只",
                    "blocks_downstream": True,
                    "stage": "gate",
                },
                {
                    "key": "k3",
                    "label": "附件指纹",
                    "status": "DEFERRED",
                    "message": "未跑到",
                    "blocks_downstream": False,
                    "stage": "review",
                },
            ],
        }
    }
    html = _gates_block(ui)
    assert 'badge--full">通过' in html
    assert 'badge--fail">失败' in html
    assert 'badge--none">未复核' in html
    assert "不代表失败" not in html
    assert "差 3 只" in html


def test_gates_block_missing_shows_error() -> None:
    """当日无 gates 产物时直接给出「未落盘」与读取器的原因。

    功能：ok=False 走空态，不伪造八项。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    html = _gates_block({"gates": {"ok": False, "error": "当日门禁明细未落盘"}})
    assert "当日门禁明细未落盘" in html
    assert "未落盘" in html


def test_mode_block_renders_five_rows() -> None:
    """m1_mode 五段只数原样渲染，不做跨段相加。

    功能：full/lite/none/none_no_source/none_suspended 逐段列出。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "screen": {
            "ok": True,
            "as_of": PRICE_DATE,
            "m1_mode": {
                "full": 3965,
                "lite": 35,
                "none": 422,
                "none_no_source": 420,
                "none_suspended": 2,
            },
        }
    }
    html = _mode_block(ui)
    assert "3,965" in html and "35" in html and "422" in html
    assert "跨段数字不可拼接比较" not in html


def test_trades_table_filters_by_trade_date() -> None:
    """成交表按交易日过滤：当日视图只留当天行，全量视图保留全部。

    功能：钉住 only_as_of 的过滤语义与净额/费用列。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    rows = [
        {
            "trade_date": "2026-12-11",
            "code": "002155",
            "name": "湖南黄金",
            "side": "买入",
            "qty": 3500,
            "price_raw_cents": 1657,
            "cost_total_cents": 5801240,
            "net_proceeds_cents": None,
            "fee_cents": 1740,
            "tax_cents": 0,
            "op_type": "建仓",
            "close_reason": None,
        },
        {
            "trade_date": "2026-12-07",
            "code": "600036",
            "name": "招商银行",
            "side": "卖出",
            "qty": 1500,
            "price_raw_cents": 4224,
            "cost_total_cents": None,
            "net_proceeds_cents": 6336000,
            "fee_cents": 1900,
            "tax_cents": 31680,
            "op_type": "止盈",
            "close_reason": "估值分位",
        },
    ]
    ui = {"trades": {"ok": True, "rows": rows}}
    today = _trades_table(ui, "当日", only_as_of="2026-12-11")
    assert "湖南黄金" in today and "招商银行" not in today
    everything = _trades_table(ui, "全部")
    assert "湖南黄金" in everything and "招商银行" in everything
    assert "335.80" in everything  # 费用合计 1,900 + 31,680 分


def test_plans_conclusion_sign_color() -> None:
    """三账户结论表把当日/累计盈亏按正负着色。

    功能：profit_day 为负走 .down，为正走 .up。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "plans": {
            "traders": [
                {
                    "trader_id": "rightlong",
                    "ok": True,
                    "trader": "右侧长期持有交易员",
                    "as_of": PRICE_DATE,
                    "summary": {
                        "total_asset_cents": 7257458,
                        "profit_day_cents": -5000,
                        "profit_day_pct": -0.07,
                        "profit_cum_cents": 344760,
                        "cash_cents": 1111458,
                        "market_value_cents": 6146000,
                        "candidate_count": 32,
                    },
                    "sell_orders": [],
                    "buy_orders": [],
                    "candidates": [],
                }
            ]
        }
    }
    html = _plans_conclusion(ui)
    assert "72,574.58" in html
    assert '<td class="is-num down">-50.00</td>' in html
    assert '<td class="is-num up">3,447.60</td>' in html


def test_candidates_only_tier_a() -> None:
    """A 档清单行取自全量明细的 A 行；一个都没有时如实写无，不退回候选列表。

    功能：钉住行来源（screen_a.rows）与空态措辞，候选里的 tier 不再决定清单行。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    rows = [
        {
            "trader_id": "right",
            "ok": True,
            "trader": "右侧交易员",
            "as_of": PRICE_DATE,
            "summary": {},
            "sell_orders": [],
            "buy_orders": [],
            "candidates": [{"code": "600930", "name": "国投电力", "tier": "A"}],
        },
        {
            "trader_id": "leftlong",
            "ok": True,
            "trader": "左侧长期持有交易员",
            "as_of": PRICE_DATE,
            "summary": {},
            "sell_orders": [],
            "buy_orders": [],
            "candidates": [{"code": "300658", "name": "延江股份", "tier": ""}],
        },
    ]
    ui = {
        "plans": {"traders": rows},
        "screen_a": {"ok": True, "rows": [{"code": "600930", "name": "国投电力"}]},
    }
    html = _screen_candidates(ui)
    assert "600930" in html and "300658" not in html
    empty = _screen_candidates(
        {"plans": {"traders": rows}, "screen_a": {"ok": True, "rows": []}}
    )
    assert "当日没有 A 档标的" in empty
    assert "300658" not in empty


def test_ban_block_uses_last_five_trade_dates() -> None:
    """禁买期只认最近 5 个交易日内的「止损」离场。

    功能：更早的止损与其它 op_type 都不算生效中。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    dates = [
        "2026-11-24",
        "2026-11-25",
        "2026-11-26",
        "2026-11-27",
        "2026-11-30",
        "2026-12-07",
    ]
    rows = [
        {
            "trade_date": date,
            "code": f"00000{index}",
            "name": "样本",
            "op_type": "止损",
            "close_reason": "破颈线",
        }
        for index, date in enumerate(dates)
    ]
    rows.append(
        {
            "trade_date": "2026-12-07",
            "code": "600036",
            "name": "招商银行",
            "op_type": "止盈",
            "close_reason": "估值分位",
        }
    )
    html = _ban_block({"trades": {"ok": True, "rows": rows}})
    assert "2026-11-24" not in html  # 窗口外
    assert "2026-12-07" in html  # 窗口内
    assert "招商银行" not in html  # 非止损


def test_screen_counts_lists_two_calibers() -> None:
    """选股结果并列 main 与 east 两口径，注明不可相加。

    功能：钉住池规模与两行口径。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "screen": {
            "ok": True,
            "as_of": PRICE_DATE,
            "pool": 4422,
            "main": {"A": 35, "B": 87, "C": 22, "D": 4278, "sum": 4422},
            "east": {"A": 30, "B": 80, "C": 20, "D": 4292, "sum": 4422},
        }
    }
    html = _screen_counts(ui)
    assert "4,422" in html
    assert "main（主口径）" in html and "east（东财口径）" in html
    assert "不可相加" not in html


def test_funnel_block_renders_layers_and_reasons() -> None:
    """有 funnel 键时逐层出进/出/剔除与成因。

    功能：钉住六层表格的行数与成因文案。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {
        "screen": {
            "ok": True,
            "as_of": PRICE_DATE,
            "funnel": [
                {
                    "stage": "全池 → 可交易池",
                    "in": 4606,
                    "out": 4422,
                    "dropped": 184,
                    "reasons": {"tradable ≠ 1": 184},
                },
                {
                    "stage": "F 四项全过",
                    "in": 4422,
                    "out": 4380,
                    "dropped": 42,
                    "reasons": {"F1 未过": 30, "F2 未过": 15},
                },
                {
                    "stage": "M1 可判",
                    "in": 4380,
                    "out": 4380,
                    "dropped": 0,
                    "reasons": {},
                },
            ],
        }
    }
    html = _funnel_block(ui)
    assert "全池 → 可交易池" in html and "4,606" in html and "184" in html
    assert "F1 未过" in html and "F2 未过" in html
    body = html.split("<tbody>", 1)[1]
    assert body.count("<tr>") == 3


def test_funnel_block_without_key_keeps_empty_state() -> None:
    """screen 产物无 funnel 键时如实空态，不画假漏斗。

    功能：钉住「缺键即空态」。
    参数：无。
    返回：无。
    异常：不符即 AssertionError。
    副作用：无。
    """
    ui = {"screen": {"ok": True, "as_of": PRICE_DATE, "funnel": None}}
    html = _funnel_block(ui)
    assert "不含逐层剔除明细" in html
    assert "无 funnel 键" not in html
    assert "<table" not in html
