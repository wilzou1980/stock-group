"""W57 独立验证：Q-35 分批比例 + Q-38 强制清仓。

功能：
    测试工程师独立复验后端开发工程师 W54 的交付，按契约原文与决策记录自造场景，
    不沿用开发自测数字。覆盖派工单 V-1~V-11。

    本文件新建、只属测试工程师（C-01）：不改 `test_add_ratio.py` /
    `test_force_exit.py`（开发师创建，只读对照），不改任何 `stockgroup/` 代码。

    其中 `test_v2_call_chain_passes_last_batch_amount` 是一条**会失败**的用例：
    它按契约断言「第 3 批上限取上一批实际成交金额 × 80%」，而实现传的是
    累计成本，导致上限被放宽。按 E-03 不放宽、不注释，如实留红并报缺陷。

参数：无。
返回：无。
异常：断言失败即 AssertionError。
副作用：只用 :memory: 库与纯计算，不落盘。
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

sys.path.insert(0, r"D:\AI文档\软件开发")
sys.path.insert(0, r"D:\AI文档\软件开发\tests\unit")

import test_add_position as tap  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup import config
from stockgroup.account.models import (
    CLOSE_REASON_DELIST,
    CLOSE_REASON_ST,
    OP_TYPE_STOP_LOSS,
    Holding,
)
from stockgroup.traders import addposition, forceexit
from stockgroup.traders.buy import plan_buy
from stockgroup.traders.leftlong import LeftLongTrader
from stockgroup.traders.right import RightTrader
from stockgroup.traders.rightlong import RightLongTrader

# ---------------------------------------------------------------- Q-35 分批


def _cents(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


TOTAL_ASSET_CENTS = 20_000_000
BUDGET_CENTS = addposition._budget_cents(TOTAL_ASSET_CENTS)  # 实测 6,666,667


def test_v1_first_batch_is_forty_percent_not_capped_by_divisor() -> None:
    """V-1 首批 = 预算 × 40%，且不受「每批 ≤ 预算 1/3」约束。"""
    assert config.ADD_POSITION_FIRST_RATIO == Decimal("0.40")
    first = addposition.first_batch_budget_cents(BUDGET_CENTS)
    assert first == _cents(Decimal(BUDGET_CENTS) * Decimal("0.40"))
    divisor_cap = _cents(Decimal(BUDGET_CENTS) / config.ADD_POSITION_BATCH_DIVISOR)
    assert first > divisor_cap, (
        f"首批 40%（{first}）必须大于预算 1/3（{divisor_cap}），否则 40% 被条件④压回去"
    )


def test_v2_decay_math_uses_previous_batch_amount() -> None:
    """V-2（纯函数层）per_batch_cap_cents 按传入的「上一批金额」×80% 递减。

    这条只验函数算法本身；传参口径（调用方传的是不是上一批金额）由下一条负责。
    """
    first = addposition.first_batch_budget_cents(BUDGET_CENTS)  # 2,666,667
    second = addposition.per_batch_cap_cents(BUDGET_CENTS, first)
    third = addposition.per_batch_cap_cents(BUDGET_CENTS, second)
    assert second == _cents(Decimal(first) * Decimal("0.80"))  # 2,133,334
    assert third == _cents(Decimal(second) * Decimal("0.80"))  # 1,706,667
    assert second > third, "逐批必须递减"


def test_v2_call_chain_passes_last_batch_amount() -> None:
    """V-2（调用链层·会失败）第 3 批上限须取「上一批实际成交金额」×80%。

    契约 `trader-contracts.md` §2.7② 条件 4 落点写「trade 表上一笔 side='买入'
    的 cost_total_cents」，Q-35 决策 §4.3 写「不许把前一批金额理解为预算占比，
    它取的是上一批实际成交金额」。

    反例数据：预算 6,666,667 分；首批 2,666,667；第 2 批实际成交 2,133,334。
    契约口径第 3 批上限 = 2,133,334 × 0.8 = 1,706,667 分。
    实现口径：check_add_position 传 holding.cost_total_cents（累计 4,800,001），
    得 min(4,800,001×0.8, 6,666,667÷3) = 2,222,222 分，放宽 515,555 分；
    实际买入含费 1,860,558 分，超契约上限 153,891 分。
    """
    budget = BUDGET_CENTS
    first = addposition.first_batch_budget_cents(budget)  # 2,666,667
    second_actual = 2_133_334  # 第 2 批实际成交
    cumulative = first + second_actual  # 第 3 批时合并态持仓累计成本

    # 持仓处于「第 2 批合并后」状态：cost_total_cents = 累计成本
    held = Holding(
        account_id="leftlong",
        code="601398",
        name="工商银行",
        qty=26_600 + 21_333,
        cost_total_cents=cumulative,
        cost_px_cents=_cents(Decimal(cumulative) / Decimal(26_600 + 21_333)),
        stop_price_cents=800,
        buy_date="2026-11-01",
    )
    # 捕获 check_add_position 实际传给递减函数的第二参数
    original = addposition.per_batch_cap_cents
    captured: dict[str, int] = {}

    def spy(budget_cents: int, last_batch_cost_total_cents: int) -> int:
        captured["last"] = last_batch_cost_total_cents
        return original(budget_cents, last_batch_cost_total_cents)

    addposition.per_batch_cap_cents = spy
    try:
        decision = addposition.check_add_position(
            trader_id=addposition.ADD_POSITION_ACCOUNT,
            holding=held,
            as_of=date.fromisoformat(tap.AS_OF_AFTER_SIX_DAYS),
            price_cents=100,
            cash_cents=TOTAL_ASSET_CENTS,
            total_asset_cents=TOTAL_ASSET_CENTS,
            bars=tap.make_bars(),
            valuation=tap.good_valuation(),
            indicators=tap.good_indicators(),
            conn=tap.build_conn(),
            budget_cents=budget,
        )
    finally:
        addposition.per_batch_cap_cents = original

    contract_cap = _cents(Decimal(second_actual) * config.ADD_POSITION_DECAY_RATIO)
    actual_last = captured.get("last")
    assert actual_last == second_actual, (
        f"契约要求『上一批实际成交金额』={second_actual} 分作为递减基数，"
        f"实现实际传入 {actual_last} 分（=合并态累计成本 {cumulative}），"
        f"第 3 批上限因此由契约 {contract_cap} 放宽到 "
        f"{addposition.per_batch_cap_cents(budget, actual_last) if actual_last else 'N/A'} 分"
    )
    # 本批实际含费成本不得超契约上限
    assert decision.allowed and decision.cost_total_cents <= contract_cap, (
        f"第 3 批实际买入 {decision.cost_total_cents} 分超过契约上限 {contract_cap} 分"
    )


@pytest.mark.parametrize("prev_ratio", ["0.40", "0.32", "0.256", "0.2048", "0.16"])
def test_v3_divisor_never_binds_from_second_batch(prev_ratio: str) -> None:
    """V-3 数值证明：第 2 批起递减值恒 < 预算 1/3，条件④恒不生效。"""
    prev = _cents(Decimal(BUDGET_CENTS) * Decimal(prev_ratio))
    decay_cap = _cents(Decimal(prev) * config.ADD_POSITION_DECAY_RATIO)
    divisor_cap = _cents(Decimal(BUDGET_CENTS) / config.ADD_POSITION_BATCH_DIVISOR)
    assert decay_cap < divisor_cap, (
        f"上一批为预算 {prev_ratio} 时递减值 {decay_cap} 应小于 1/3 上限 {divisor_cap}"
    )


def test_v4_no_fixed_batch_limit() -> None:
    """V-4 无固定批数上限：按上限逐批递减，第 6 批累计用满预算。"""
    cum = 0
    prev = addposition.first_batch_budget_cents(BUDGET_CENTS)
    batches = 0
    for _ in range(12):
        cap = addposition.per_batch_cap_cents(BUDGET_CENTS, prev)
        cum += cap
        batches += 1
        prev = cap
        if cum >= BUDGET_CENTS:
            break
    # 契约 §2.7④「4~5 批内即用满预算」；首批 40% 后需 6 批（含首批）才越过 100%
    assert 4 <= batches <= 6, f"批数应由递减自然收敛到 4~6 批，实得 {batches} 批"
    assert cum >= BUDGET_CENTS, f"累计 {cum} 应用满预算 {BUDGET_CENTS}"


def _first_batch_qty(trader: Any) -> int:
    """走真实 plan_buy 首仓分支取股数。"""

    class Cand:
        code = "601398"
        name = "工商银行"

    plan = plan_buy(
        trader=trader,
        candidate=Cand(),
        as_of=date(2026, 12, 8),
        price_cents=100,
        cash_cents=TOTAL_ASSET_CENTS,
        total_asset_cents=TOTAL_ASSET_CENTS,
        held_codes=[],
    )
    return int(plan["qty"]) if plan else 0


def test_v5_only_leftlong_has_forty_percent() -> None:
    """V-5 仅左长首批压 40%；右长与右交首仓 100%（≤总资产 1/3）一次到位。"""
    assert _first_batch_qty(LeftLongTrader()) == 26_600  # 预算 40% ÷ 100 分/股
    for trader in (RightLongTrader(), RightTrader()):
        assert _first_batch_qty(trader) == 66_600, (
            f"{trader.trader_id} 不受 40% 约束，应 66,600 股"
        )


# --------------------------------------------------------------- Q-38 强制清仓

AS_OF_TEXT = "2026-12-02"
AS_OF_DATE = date(2026, 12, 2)


class _PoolData:
    """带可交易池的假数据端口（只读八方法）。"""

    def __init__(
        self, pool: list[dict[str, Any]], bars: dict[str, list[dict[str, Any]]]
    ) -> None:
        self._pool, self._bars = pool, bars

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        return self._pool

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        rows = self._bars.get(code, [])
        return rows[-count:] if count > 0 else rows

    def snapshot(self, c: str, a: str) -> None:
        return None

    def indicators(self, c: str, a: str) -> None:
        return None

    def moneyflow(self, c: str, a: str) -> None:
        return None

    def valuation(self, c: str, a: str) -> None:
        return None

    def hi_lo_52w(self, c: str, a: str) -> None:
        return None

    def industry(self, c: str, a: str) -> None:
        return None

    def close_on(self, c: str, d: str) -> None:
        return None


def _bar(
    close: int, low: int, trade_date: str | None = None, open_c: int | None = None
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "open_cents": open_c if open_c is not None else close,
        "high_cents": close + 20,
        "low_cents": low,
        "close_cents": close,
        "vol": 1000,
    }
    if trade_date:
        row["trade_date"] = trade_date
    return row


def _held(
    code: str, cost: int = 1_000_000, stop: int = 900, buy: str = "2026-11-20"
) -> Holding:
    return Holding(
        account_id="rightlong",
        code=code,
        name="示例",
        qty=1000,
        cost_total_cents=cost,
        cost_px_cents=cost // 1000,
        stop_price_cents=stop,
        buy_date=buy,
    )


def _row(
    code: str, st: Any = 0, delist: Any = "", name: str = "示例"
) -> dict[str, Any]:
    return {"code": code, "name": name, "st": st, "delist_phase": delist}


def _run(
    holdings: list[Holding],
    pool: list[dict[str, Any]],
    bars: dict[str, list[dict[str, Any]]],
) -> list[Any]:
    return RightLongTrader().apply_stops(holdings, AS_OF_DATE, _PoolData(pool, bars))


@pytest.mark.parametrize(
    "st,delist,should_hit,reason",
    [
        (1, "", True, CLOSE_REASON_ST),
        ("1", "", True, CLOSE_REASON_ST),
        (0, "1", True, CLOSE_REASON_DELIST),
        (0, " 1 ", True, CLOSE_REASON_DELIST),
        (0, "0", False, None),  # 字符串零不得当真
        (0, "", False, None),
        (0, 0, False, None),  # 整数零
        (0, None, False, None),
        (None, "", False, None),
    ],
)
def test_v6_trigger_and_string_zero_guard(
    st: Any, delist: Any, should_hit: bool, reason: str | None
) -> None:
    """V-6 st==1 或 delist_phase 非 ''/'0' 触发；'0' 不得当真。"""
    code = "600001"
    ds = _run(
        [_held(code)], [_row(code, st=st, delist=delist)], {code: [_bar(1000, 990)]}
    )
    if should_hit:
        assert len(ds) == 1 and ds[0].close_reason == reason, (
            f"st={st!r},delist={delist!r} 应触发 {reason}，实得 {ds}"
        )
    else:
        assert ds == [], f"st={st!r},delist={delist!r} 不应触发，实得 {len(ds)} 条"


def test_v7_price_is_today_close() -> None:
    """V-7 执行价 = 触发当日收盘价（非前一日收盘、非当日开盘）。"""
    code = "600001"
    bars = [
        _bar(900, 890, open_c=890),
        _bar(910, 900, open_c=900),
        _bar(1234, 1200, open_c=1100),
    ]  # 前一日收 910 / 当日开 1100 / 当日收 1234
    ds = _run([_held(code)], [_row(code, st=1)], {code: bars})
    assert len(ds) == 1
    assert ds[0].price_cents == 1234, (
        f"执行价应取当日收盘 1234，实得 {ds[0].price_cents}（前一日 910 / 当日开盘 1100）"
    )


def test_v8_suspended_no_prev_close_and_reason() -> None:
    """V-8 停牌降级：不得用前一日收盘凑，reason 写明停牌事实。

    注：契约正面要求「用复牌后首个交易日收盘价」，本实现留 price_cents=None
    待执行层回填（开发师 W54 回执 §五.3 已登记），此用例钉住的是「不凑前一日」
    与「reason 写明」两件事；正面填价缺口在回执单列。
    """
    code = "600001"
    bars = [_bar(900, 890, trade_date="2026-12-01")]  # 前一日 K，当日无
    ds = _run([_held(code)], [_row(code, st=1)], {code: bars})
    assert len(ds) == 1
    assert ds[0].price_cents is None, (
        f"停牌时不得用前一日收盘 900 凑，实得 {ds[0].price_cents}"
    )
    assert "停牌" in ds[0].reason, f"reason 须写明停牌事实，实得 {ds[0].reason!r}"
    assert "复牌" in ds[0].reason, f"reason 须写明降级为复牌首日，实得 {ds[0].reason!r}"
    assert ds[0].deferred is False


def test_v9_force_exit_before_five_percent_line() -> None:
    """V-9 第 0 步排在乙之前：同日同时满足时按强制清仓记一条。"""
    code = "600001"
    # 成本 1,000,000 分 / 1000 股 = 1000 分/股，5% 线 = 950 分；最低价给 940 真触发乙
    ds = _run([_held(code)], [_row(code, st=1)], {code: [_bar(1000, 940, open_c=1000)]})
    assert len(ds) == 1, f"同日双触发应只记一条，实得 {len(ds)} 条"
    assert ds[0].source == forceexit.SOURCE_FORCE_ST, (
        f"同日双触发须记强制清仓，实得 {ds[0].source!r}"
    )


@pytest.mark.parametrize(
    "st,delist,expect_reason",
    [(1, "", CLOSE_REASON_ST), (0, "1", CLOSE_REASON_DELIST)],
)
def test_v10_op_type_and_close_reason(st: Any, delist: Any, expect_reason: str) -> None:
    """V-10 落库口径：op_type='止损'，close_reason=ST强制/退市强制。"""
    code = "600001"
    ds = _run(
        [_held(code)], [_row(code, st=st, delist=delist)], {code: [_bar(1000, 990)]}
    )
    assert len(ds) == 1
    assert ds[0].op_type == OP_TYPE_STOP_LOSS
    assert ds[0].close_reason == expect_reason


def test_v11_negative_control_short_circuits_step_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-11 反向对照：短路第 0 步后，V-6/7/9/10 的强制清仓判定全部消失。

    这条自身应通过——它证明前述正向断言确实依赖第 0 步（断言承重，非假绿）。
    """
    monkeypatch.setattr(forceexit, "force_exit_map", lambda *a, **k: {})

    code = "600001"
    # V-6 st=1
    assert _run([_held(code)], [_row(code, st=1)], {code: [_bar(1000, 990)]}) == []
    # V-7 执行价场景
    bars = [_bar(900, 890), _bar(910, 900), _bar(1234, 1200, open_c=1100)]
    assert _run([_held(code)], [_row(code, st=1)], {code: bars}) == []
    # V-9 优先级场景：短路第0步后「强制清仓」那条消失，退化为乙-5%线（该场景最低价940真触发乙）
    ds9 = _run(
        [_held(code)], [_row(code, st=1)], {code: [_bar(1000, 940, open_c=1000)]}
    )
    assert all(
        d.source not in (forceexit.SOURCE_FORCE_ST, forceexit.SOURCE_FORCE_DELIST)
        for d in ds9
    ), f"短路第0步后不应再有强制清仓来源，实得 {[d.source for d in ds9]}"
    # V-10 退市
    assert (
        _run([_held(code)], [_row(code, delist="1")], {code: [_bar(1000, 990)]}) == []
    )
