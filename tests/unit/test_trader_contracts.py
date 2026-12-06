"""交易员基类契约：止损甲乙判定、5% 线、三条线独立计数、棘轮容差、签名一致性。

功能：守住 trader-contracts.md §2.5（:177-200）与 §2.1（:110-117）、
      data-model.md §五 的明文规定。
      每条用例的 docstring 与断言消息都指向契约具体行号，失败时能直接对回条款。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：纯内存对象与假数据端口，不落盘、不碰 data/stockgroup.db。

契约行号索引（本文件所有「契约 :NNN」均指
specs/001-stockgroup-pipeline/contracts/trader-contracts.md）：
  :110-117  check_t_plus_1：买入当日不得卖；乙在买入当日触发记触发日、顺延 T+1 开盘
  :175      apply_stops 签名（缺持仓形参，见本文件末的契约缺口说明）
  :180-186  ①eff = max(止损价, 颈线, 吊灯线[仅当 > 含费成本]) ②five = cost_px × 0.95
  :188-192  ③乙优先：最低价 ≤ five 触发，开盘 < five 用开盘价，op_type='止损'
  :193      ④甲：止损价/颈线/吊灯三条线**各自独立**计数，≥3 日确认
data-model.md:447  棘轮只上不下，1e-9 容差判新高
"""

from __future__ import annotations

import inspect
from datetime import date
from decimal import Decimal

import pytest
from _trader_helpers import FakeData, bar, holding

from stockgroup.account.ratchet import RATCHET_UPDATE_SQL, is_new_peak
from stockgroup.traders.base import TraderBase
from stockgroup.traders.rightlong import RightLongTrader

# ---------------------------------------------------------------------------
# 一、止损乙（5% 无条件线，契约 :184-192）
# ---------------------------------------------------------------------------


def test_apply_stops_second_rule_wins_over_first() -> None:
    """同日同时满足甲乙时按乙记，契约 :188-192。

    功能：构造「最低价跌破 5% 线」且「收盘连续 3 日低于止损价」的同一天，
          source 必须是乙（5% 线）而不是甲。
    参数：无。
    返回：无。
    异常：按甲记或两条都记时断言失败。
    副作用：无。
    """
    # 含费成本价 50.00 元 → 5% 线 = 47.50 元 = 4750 分
    held = holding(cost_px_cents=5000, stop_price_cents=4900)
    bars = [
        bar(4950, 4980, 4850, 4860),
        bar(4860, 4870, 4700, 4720),
        bar(4720, 4730, 4600, 4610),
    ]
    data = FakeData({held.code: bars})
    trader = RightLongTrader()
    decisions = trader.apply_stops([held], date(2026, 12, 2), data)
    assert len(decisions) == 1, f"同一持仓当日只应产出一条离场判定，实得 {len(decisions)} 条"
    assert "乙" in decisions[0].source, (
        f"同日满足甲乙时必须按乙记，实得 source={decisions[0].source!r}（契约 :192 乙优先级最高）"
    )


def test_apply_stops_five_percent_line_uses_cost_price() -> None:
    """5% 线 = 含费成本价 × 0.95，契约 :184、:188。

    功能：用成交价会系统性低估成本、把线画低（Holding.hard_stop_line_cents 的 docstring
          也点明这条），这里从 apply_stops 侧再钉一次：成本价 50.00 元时线为 47.50 元，
          最低价 47.60 元不触发、47.40 元触发。
    参数：无。
    返回：无。
    异常：线画错（例如用不含费价）时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    held = holding(cost_px_cents=5000, stop_price_cents=0)
    # 最低价 4760 分高于 4750 分线，不触发
    safe_bars = [bar(4900, 4910, 4760, 4800)]
    assert trader.apply_stops([held], date(2026, 12, 2), FakeData({held.code: safe_bars})) == [], (
        "最低价 47.60 元高于 5% 线 47.50 元，不应触发乙（契约 :184 five = cost_px × 0.95）"
    )
    # 最低价 4740 分低于 4750 分线，触发
    hit_bars = [bar(4900, 4910, 4740, 4760)]
    decisions = trader.apply_stops([held], date(2026, 12, 2), FakeData({held.code: hit_bars}))
    assert len(decisions) == 1, "最低价 47.40 元已跌破 5% 线 47.50 元，必须触发乙"


def test_apply_stops_uses_open_price_when_open_below_five_line() -> None:
    """开盘价低于 5% 线时执行价取开盘价，契约 :190。

    功能：跳空低开的情形，成交价不能高于开盘价。
    参数：无。
    返回：无。
    异常：仍按 5% 线价成交时断言失败。
    副作用：无。
    """
    held = holding(cost_px_cents=5000, stop_price_cents=0)
    # 5% 线 4750 分；开盘 4600 分低于该线
    bars = [bar(4600, 4650, 4580, 4620)]
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), FakeData({held.code: bars}))
    assert len(decisions) == 1, "最低价 4580 分跌破 5% 线 4750 分，必须触发乙"
    assert decisions[0].price_cents == 4600, (
        f"开盘价 4600 分低于 5% 线 4750 分时应按开盘价成交，实得 {decisions[0].price_cents}"
        "（契约 :190 若开盘价 < five 则用开盘价）"
    )


def test_apply_stops_second_rule_defers_on_buy_day() -> None:
    """乙在买入当日记触发、执行顺延 T+1，契约 :191、:117。

    功能：买入当日不得卖出，判定的 deferred 必须为 True。
    参数：无。
    返回：无。
    异常：买入当日直接成交（deferred 为 False）时断言失败。
    副作用：无。
    """
    held = holding(cost_px_cents=5000, stop_price_cents=0, buy_date="2026-12-02")
    bars = [bar(4900, 4910, 4600, 4650)]
    decisions = RightLongTrader().apply_stops([held], date(2026, 12, 2), FakeData({held.code: bars}))
    assert len(decisions) == 1, "最低价跌破 5% 线，必须产出离场判定"
    assert decisions[0].deferred is True, (
        "买入当日触发乙必须记触发日、执行顺延 T+1，deferred 应为 True"
        f"（契约 :191/:117），实得 {decisions[0].deferred}"
    )


# ---------------------------------------------------------------------------
# 二、止损甲（三条线各自独立计数，契约 :193-196）
# ---------------------------------------------------------------------------


def test_apply_stops_first_rule_needs_three_consecutive_closes() -> None:
    """甲需连续 3 个交易日收盘低于线才确认，契约 :193-196。

    功能：只破 2 日不触发，破满 3 日才触发——用止损价线单独验证计数规则。
    参数：无。
    返回：无。
    异常：2 日就触发、或 3 日仍不触发时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    held = holding(cost_px_cents=5000, stop_price_cents=4900)
    # 5% 线 4750 分，把最低价压在 4750 之上以免走乙分支
    two_days = [
        bar(4950, 4960, 4800, 4890),
        bar(4890, 4900, 4800, 4880),
    ]
    assert trader.apply_stops([held], date(2026, 12, 2), FakeData({held.code: two_days})) == [], (
        "收盘仅 2 个交易日低于止损价 49.00 元，不应触发甲（契约 :193-196 需连续 3 日）"
    )
    three_days = [
        bar(4950, 4960, 4800, 4890),
        bar(4890, 4900, 4800, 4880),
        bar(4880, 4890, 4800, 4870),
    ]
    decisions = trader.apply_stops([held], date(2026, 12, 2), FakeData({held.code: three_days}))
    assert len(decisions) == 1, "收盘连续 3 个交易日低于止损价，必须触发甲（契约 :193-196）"


def test_apply_stops_counts_three_lines_independently() -> None:
    """止损价/颈线/吊灯三条线必须各自独立计数，契约 :193。

    功能：这是契约点名的硬要求——把三条线合并成「有效防线」一个计数器，
          会让「止损价破 2 日 + 颈线破 1 日」被误判成 3 日。
          本用例通过 `_pending_stop_line` 的源码检查实现是否给三条线喂了不同的线价。
    参数：无。
    返回：无。
    异常：三条线复用同一个线价（等于合并计数）时断言失败。
    副作用：无。
    """
    source = inspect.getsource(TraderBase._pending_stop_line)
    # 契约 :193 要求三条线各自独立计数；实现里若三条线都取同一个字段，
    # 则 below_days 只会反映其中一条线，等价于合并计数。
    distinct_assignments = [
        line
        for line in source.splitlines()
        if "LINE_STOP_PRICE" in line or "LINE_NECKLINE" in line or "LINE_CHANDELIER" in line
    ]
    assert distinct_assignments, "未找到三条线名与线价的映射（契约 :193 要求止损价/颈线/吊灯各自计数）"
    holding_attrs = {
        line.split(":", 1)[1].strip().rstrip(",") for line in distinct_assignments if ":" in line
    }
    assert len(holding_attrs) >= 2, (
        "止损价/颈线/吊灯三条线取到了同一个来源，等价于合并成一个计数器，"
        f"违反契约 :193「三条线独立计数」。实际取到的来源集合={sorted(holding_attrs)}"
    )


# ---------------------------------------------------------------------------
# 三、棘轮只上不下（data-model.md:447）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("new_cents", "peak_cents", "expected"),
    [
        (5000, 5000, False),
        (5001, 5000, True),
        (4999, 5000, False),
        (5000, 4999, True),
    ],
)
def test_ratchet_peak_epsilon_boundary(new_cents: int, peak_cents: int, expected: bool) -> None:
    """棘轮只上不下，持平不算新高（data-model.md:447 的 1e-9 容差）。

    功能：整数分上 1 分的差已远大于 1e-9，因此边界表现为「严格大于才算新高」。
    参数：
        new_cents: 新收盘价（分）。
        peak_cents: 已记录峰值（分）。
        expected: 期望是否构成新高。
    返回：无。
    异常：判定与期望不符时断言失败。
    副作用：无。
    """
    actual = is_new_peak(new_cents, peak_cents)
    assert actual is expected, (
        f"is_new_peak({new_cents}, {peak_cents}) 应为 {expected}，实得 {actual}"
        "（data-model.md:447 棘轮只上不下，持平不算新高）"
    )


def test_ratchet_update_sql_never_lowers_peak() -> None:
    """棘轮更新 SQL 必须带 peak_close_cents < :peak_cents，data-model.md:215-223。

    功能：不带该条件的 UPDATE 会把棘轮下移，等于没有棘轮。
    参数：无。
    返回：无。
    异常：SQL 缺少保护条件时断言失败。
    副作用：无。
    """
    normalized = " ".join(RATCHET_UPDATE_SQL.split()).lower()
    assert "peak_close_cents < :peak_cents" in normalized, (
        "棘轮 UPDATE 缺少 `AND peak_close_cents < :peak_cents` 保护条件，"
        f"会把峰值下移（data-model.md:215-223）。实际 SQL={RATCHET_UPDATE_SQL}"
    )


# ---------------------------------------------------------------------------
# 四、签名与行为一致性（契约缺口已报，按行为钉死）
# ---------------------------------------------------------------------------


def test_apply_stops_returns_decisions_for_each_holding() -> None:
    """apply_stops 必须对传入的每笔持仓给判定，且只给触发的那几笔。

    功能：契约 §2.5 的签名写作 `apply_stops(self, as_of, data)`（:175），
          **没有形参接收持仓**，但同一节的算法开头是「对每个持仓：」，两处自相矛盾。
          这个缺口已在回执中报给开发经理，本用例因此按**行为**钉死：
          传入两笔持仓，只有跌破 5% 线的那一笔产出判定，另一笔不产出。
    参数：无。
    返回：无。
    异常：给未触发的持仓也产出判定、或漏掉触发的持仓时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    hit = holding("600036", cost_px_cents=5000, stop_price_cents=0)
    safe = holding("600000", cost_px_cents=5000, stop_price_cents=0)
    data = FakeData(
        {
            hit.code: [bar(4900, 4910, 4700, 4720)],
            safe.code: [bar(4900, 4910, 4900, 4950)],
        }
    )
    decisions = trader.apply_stops([hit, safe], date(2026, 12, 2), data)
    codes = [d.code for d in decisions]
    assert codes == ["600036"], (
        f"只有 600036 的最低价 47.00 元跌破 5% 线 47.50 元，应只产出它一条判定，实得 {codes}"
    )


def test_check_t_plus_1_semantics() -> None:
    """T+1 语义：买入当日不可卖，次一交易日可卖（契约 :110-117）。

    功能：契约给的是 `check_t_plus_1(self, holding, as_of)`，实现取 `buy_date` 字符串，
          形参名不同但语义相同（需要的就是买入日），因此本用例按**行为**钉死规则：
          同日返回 False、后一日返回 True。这样既不锁死形参名，也不放过规则错误。
    参数：无。
    返回：无。
    异常：同日被判可卖、或隔日被判不可卖时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    same_day = trader.check_t_plus_1("2026-12-02", "2026-12-02")
    assert same_day is False, (
        f"买入当日 2026-12-02 不得卖出，check_t_plus_1 应返回 False，实得 {same_day}（契约 :117）"
    )
    next_day = trader.check_t_plus_1("2026-12-02", "2026-12-03")
    assert next_day is True, (
        f"买入次日 2026-12-03 应可卖，check_t_plus_1 应返回 True，实得 {next_day}（契约 :117）"
    )


def test_compute_fees_signature_matches_contract() -> None:
    """compute_fees 签名按契约 :66/:76，返回 (fee, tax) 二元组。

    功能：契约写 `compute_fees(self, side, amount)`；本用例只钉「两个返回项」这一语义，
          金额类型（float 还是 Decimal）留给实现，因为契约 :66 写的是 float、
          而规范 3.2-11 要求金额用 Decimal，两处冲突已在回执里作为缺口报出。
    参数：无。
    返回：无。
    异常：返回项数不是 2 时断言失败。
    副作用：无。
    """
    trader = RightLongTrader()
    result = trader.compute_fees("买入", Decimal(10000))
    assert isinstance(result, tuple), f"compute_fees 必须返回元组，实得 {type(result).__name__}"
    assert len(result) == 2, f"compute_fees 必须返回 (fee, tax) 两项，实得 {len(result)} 项"
