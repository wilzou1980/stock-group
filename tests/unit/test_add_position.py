"""左长「计划内分批」加仓的契约用例（契约 §2.7② 五条件 + §2.7③ 成本重算）。

功能：
    把 `docs/决策/拍板记录_20261207_Q27_Q33.md` §三与
    `contracts/trader-contracts.md` §2.7 的口径变成可执行断言，逐条钉住：
    ①五条件任一不满足即拒绝；②右长/右交已持仓一律返回 None（硬禁止）；
    ③`cost_px` 必须由 `cost_total / qty` 反算（用契约 §2.7⑤ 的实跑样本）；
    ④批间距按真实交易日历、上一批日计第 1 日、第 6 个交易日才可加。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：只用 `:memory:` 库，不落盘、不碰 data/stockgroup.db。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from stockgroup.account.models import Holding
from stockgroup.traders import addposition
from stockgroup.traders.buy import plan_buy
from stockgroup.traders.leftlong import LeftLongTrader, recheck_five_gates
from stockgroup.traders.right import RightTrader
from stockgroup.traders.rightlong import RightLongTrader
from stockgroup.traders.types import Candidate

# 判定日：与上一批 2026-12-01 相隔第 6 个交易日（12-05/06 休市）
AS_OF_AFTER_SIX_DAYS: str = "2026-12-08"

# 判定日：与上一批 2026-12-01 相隔第 5 个交易日（还不可以加）
AS_OF_FIFTH_DAY: str = "2026-12-07"

# 上一批成交日（契约 §2.7⑤ 的样本日）
LAST_BATCH_DAY: str = "2026-12-01"

# 2026-12 的真实交易日历（12-05/06 为周末休市，与 _trader_helpers 同源）
TRADING_DAYS: tuple[str, ...] = (
    "2026-11-30",
    "2026-12-01",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
)

# 最小库脚本：加仓判定要读 trade（含 side 与 cost_total_cents）与 bar（充当交易日历）
# 列定义对齐 stockgroup/data/migrations/003_建成交与持仓表.sql 的 trade 表：
# `id INTEGER PRIMARY KEY`（迁移原文如此，SQLite 里即 rowid 自动赋值，不用 AUTOINCREMENT）、
# `cost_total_cents INTEGER` 是条件④ 的递减基数来源（W59 修缺陷后新读这一列）。
ADD_SCHEMA_SQL: str = """
CREATE TABLE trade (
    id                INTEGER PRIMARY KEY,
    account_id        TEXT NOT NULL,
    code              TEXT NOT NULL,
    side              TEXT NOT NULL,
    qty               INTEGER NOT NULL DEFAULT 100,
    cost_total_cents  INTEGER,
    trade_date        TEXT NOT NULL
);
CREATE TABLE bar (
    kind        TEXT NOT NULL,
    code        TEXT NOT NULL,
    trade_date  TEXT NOT NULL
);
"""

# 桩里那笔「上一批买入」的含费成交金额（分），取自契约 §2.7⑤ 样本：
# 预算 6,666,667 分、首批 2,666,667 分、第 2 批实际成交 2,133,334 分。
LAST_BUY_COST_TOTAL_CENTS: int = 2_133_334


def make_bars(
    last_close_cents: int = 650,
    total: int = 60,
    top_value_cents: int = 1000,
) -> list[dict[str, Any]]:
    """造一份能通过 L_S 五门的日 K 序列。

    功能：
        按契约 §3.2 五门反推构造：峰值不在最前（`top_index >= 20`）、
        峰值后跌 35%（过门②）、峰前的日期距当日 102 个自然日（过门③）、
        当前 20 日均量只有峰前的 30%（过门④双口径）、
        最后一日收盘与最低价同时站上前 10 日双低（过门⑤）。
        日期每根递增 3 天，保证 `len=60` 时跨 177 个自然日，门③的 90 日门槛可过。

    参数：
        last_close_cents: 最后一根收盘价（分）。
        total: 日 K 根数。
        top_value_cents: 峰值收盘价（分）。

    返回：日 K 升序列表，每根含 trade_date/open_cents/high_cents/low_cents/close_cents/vol。

    异常：无。

    副作用：无。
    """
    bars: list[dict[str, Any]] = []
    base_day = date(2026, 1, 1)
    for index in range(total):
        if index < 25:
            close = 800
            vol = 1000
        elif index < 36:
            close = top_value_cents
            vol = 1200
        elif index < 50:
            close = 700
            vol = 400
        else:
            close = 600
            vol = 200
        if index == total - 1:
            close = last_close_cents
        day = base_day + timedelta(days=3 * index)
        bars.append(
            {
                "trade_date": day.isoformat(),
                "open_cents": close,
                "high_cents": close,
                "low_cents": close if index != total - 1 else 640,
                "close_cents": close,
                "vol": vol,
            }
        )
    return bars


def make_bars_high_deviation() -> list[dict[str, Any]]:
    """造一份「能过 L_S 五门、但距 MA60 正乖离 > 30%」的日 K。

    功能：
        用于测禁止项「高位追涨加仓」。构造要点（三个约束互相拉扯）：
        - 门②要求回撤 ≥30%，撞在把末根抬太高会重登峰值，
          所以峰值取第 29 根 = 1000 分、末根 = 700 分，回撤正好 −30%；
        - 门③要求峰值距当日 ≥90 个自然日，日期每根递增 3 天，
          峰值在第 29 根、末根第 59 根 → 30 × 3 = 90 天，卡线过；
        - 禁止项要求正乖离 > 30%，而 MA60 覆盖全部 60 根，
          只能让除峰值与末根之外的 58 根都压到 500 分，
          使均值 ≈ 511.67 分 → 700/511.67 − 1 ≈ 36.8%；
        - 门⑤要求末根收盘与最低同时高于前 10 日双低，末根 low 取 690 分。

    参数：无。

    返回：60 根日 K 升序列表。

    异常：无。

    副作用：无。
    """
    bars: list[dict[str, Any]] = []
    base_day = date(2026, 1, 1)
    for index in range(60):
        if index == 29:
            close = 1000
            vol = 1200
        elif index == 59:
            close = 700
            vol = 200
        else:
            close = 500
            vol = 1000 if index < 29 else 200
        day = base_day + timedelta(days=3 * index)
        bars.append(
            {
                "trade_date": day.isoformat(),
                "open_cents": close,
                "high_cents": close,
                "low_cents": 690 if index == 59 else close,
                "close_cents": close,
                "vol": vol,
            }
        )
    return bars


def good_valuation() -> dict[str, str]:
    """造一份过门①的估值分位字典。

    功能：PE 分位 5% ≤ 15%，三套取最小值仍为 5%。

    参数：无。

    返回：估值字典。

    异常：无。

    副作用：无。
    """
    return {"pe_pct_5y": "5", "pb_pct_5y": "9", "ps_pct_5y": "12"}


def good_indicators() -> dict[str, Any]:
    """造一份过四道基本面门槛的财务指标字典。

    功能：
        F1 `np_kcf_ytd > 0`、F2 `deduct_q`/`deduct_qoq` 均 > 0、
        F3 `roe_w >= 8`、F4 `cf_to_np_status == '正常'` 且 `cf_to_np >= 0.5`。

    参数：无。

    返回：指标字典。

    异常：无。

    副作用：无。
    """
    return {
        "np_kcf_ytd": "1000000",
        "deduct_q": "300000",
        "deduct_qoq": "0.12",
        "roe_w": "10.5",
        "cf_to_np_status": "正常",
        "cf_to_np": "1.2",
    }


def build_conn(
    account_id: str = "leftlong",
    last_buy_day: str = LAST_BATCH_DAY,
    sell_today: str | None = None,
    last_buy_cost_total_cents: int | None = LAST_BUY_COST_TOTAL_CENTS,
    extra_buys: tuple[tuple[str, int, int], ...] = (),
) -> sqlite3.Connection:
    """建一个含 trade 与 bar 的内存库，按用例需要写入历史成交。

    功能：
        `bar` 表充当唯一交易日历（`kind='daily'`，不按 code 过滤）；
        `trade` 表按需写入上一批买入，或写一笔当日卖出用于测「同日既买又卖」禁止项。

        上一批买入会带上 `cost_total_cents`（条件④ 的递减基数来源）。传
        `last_buy_cost_total_cents=None` 可造「该列为 NULL」的场景，传 0 或负数
        可造非正场景，两者都应触发 fail-closed。

        `extra_buys` 用于造**同日多笔买入**：逐项 (trade_date, qty, cost_total_cents) 追加，
        **插入顺序即 id 顺序**，所以最后追加的那笔 id 最大，也才是
        `_last_buy_cost_total` 用 `ORDER BY id DESC LIMIT 1` 该取到的一笔。
        这样能测出「取最近一笔」而不是「取最大值 / 求和 / 取最小值」。

    参数：
        account_id: 成交所属账户。
        last_buy_day: 上一批买入日。
        sell_today: 若给日期，则在该日再写一笔卖出。
        last_buy_cost_total_cents: 上一批买入的含费成交金额（分）；None 写 NULL。
        extra_buys: 额外追加的买入 [(trade_date, qty, cost_total_cents), …]，
            排在上一批之后，每笔金额独立指定（便于让 SUM/max/min 三种错法都现形）。

    返回：已提交的连接。

    异常：建表失败时抛 sqlite3.Error。

    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(ADD_SCHEMA_SQL)
    conn.execute(
        "INSERT INTO trade (account_id, code, side, qty, cost_total_cents, trade_date)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (account_id, "601398", "买入", 7700, last_buy_cost_total_cents, last_buy_day),
    )
    if sell_today is not None:
        conn.execute(
            "INSERT INTO trade (account_id, code, side, qty, cost_total_cents, trade_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, "601398", "卖出", 100, None, sell_today),
        )
    for buy_day, buy_qty, buy_cost in extra_buys:
        conn.execute(
            "INSERT INTO trade (account_id, code, side, qty, cost_total_cents, trade_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, "601398", "买入", buy_qty, buy_cost, buy_day),
        )
    conn.executemany(
        "INSERT INTO bar (kind, code, trade_date) VALUES ('daily', '601398', ?)",
        [(day,) for day in TRADING_DAYS],
    )
    conn.commit()
    return conn


def held_601398() -> Holding:
    """构造契约 §2.7⑤ 样本里的持仓（601398 已持 7,700 股、含费总成本 65,014.95 元）。

    功能：直接对齐契约样本，便于第 3 条用例逐位比对。

    参数：无。

    返回：Holding 实例（含费总成本 6,501,495 分）。

    异常：无。

    副作用：无。
    """
    return Holding(
        account_id="leftlong",
        code="601398",
        name="工商银行",
        qty=7700,
        cost_total_cents=6501495,
        cost_px_cents=844,
        stop_price_cents=800,
        buy_date="2026-11-01",
    )


class _Unset:
    """区分「调用方没传」与「调用方显式传了 None」的哨兵。

    功能：
        估值/财务/日 K 三个参数都允许 None（表示数据取不到），而用例又需要
        「不传就用默认好数据」——两种语义不能共用 None 这一个值，否则
        `check(valuation=None)` 会被静默替换成默认值，测「数据缺失」的用例永远绿。

    参数：无。
    返回：无。
    异常：无。
    副作用：无。
    """


_UNSET: Any = _Unset()


def check(
    trader_id: str = "leftlong",
    holding: Any = _UNSET,
    as_of_text: str = AS_OF_AFTER_SIX_DAYS,
    price_cents: int = 850,
    cash_cents: int = 2_000_000,
    total_asset_cents: int = 20_000_000,
    bars: Any = _UNSET,
    valuation: Any = _UNSET,
    indicators: Any = _UNSET,
    conn: sqlite3.Connection | None = None,
    budget_cents: int | None = None,
) -> addposition.AddPositionDecision:
    """按默认「五条件全满足」的输入调一次加仓判定，用例只改需要破坏的那一项。

    功能：把十来个参数收成一处，让每条用例只表达「我破坏了哪个条件」。

    参数：
        trader_id: 账户标识。
        holding: 在手持仓，不传用契约样本。
        as_of_text: 判定日。
        price_cents: 本批计划成交价（分/股）。
        cash_cents: 可用现金（分）。
        total_asset_cents: 总资产（分）。
        bars: 日 K，不传用能过五门的那份；显式传 None 表示数据取不到。
        valuation: 估值分位，不传用能过门①的那份；显式传 None 表示取不到。
        indicators: 财务指标，不传用能过四道门槛的那份；显式传 None 表示取不到。
        conn: 连接，不传建一个含上一批买入的内存库。
        budget_cents: 建仓当时算出的单只预算（分）；不传则按当前总资产 1/3 计。
            条件②用它、条件⑤用当前总资产 1/3，两者在真实建仓后总资产变化时不相等。

    返回：判定结果。

    异常：无。

    副作用：缺省连接是内存库，调用方负责关闭。
    """
    real_conn = conn if conn is not None else build_conn()
    return addposition.check_add_position(
        trader_id=trader_id,
        holding=held_601398() if isinstance(holding, _Unset) else holding,
        as_of=date.fromisoformat(as_of_text),
        price_cents=price_cents,
        cash_cents=cash_cents,
        total_asset_cents=total_asset_cents,
        bars=make_bars() if isinstance(bars, _Unset) else bars,
        valuation=good_valuation() if isinstance(valuation, _Unset) else valuation,
        indicators=good_indicators() if isinstance(indicators, _Unset) else indicators,
        conn=real_conn,
        budget_cents=budget_cents,
    )


def test_merge_cost_matches_contract_sample() -> None:
    """成本合并必须逐位对上契约 §2.7⑤ 的实跑样本。

    功能：
        已持 7,700 股、含费总成本 65,014.95 元（6,501,495 分），
        再买 1,000 股 @8.50（本批含费 8,502.55 元 = 850,255 分）→
        `qty_new=8,700`、`cost_total_new=73,517.50` 元（7,351,750 分）、
        `cost_px_new=8.4503` 元。`cost_px` 必须由总成本 ÷ 股数反算，
        用两批单价加权平均会差一分。

    参数：无。
    返回：无。
    异常：任一数值不符即断言失败。
    副作用：无。
    """
    qty_new, cost_new, px_cents, px_yuan = addposition.merge_cost(
        qty_old=7700,
        cost_total_old_cents=6501495,
        batch_cost_total_cents=850255,
        batch_qty=1000,
    )
    assert qty_new == 8700, f"合并后股数应为 8,700，实得 {qty_new}"
    assert cost_new == 7351750, f"合并后含费总成本应为 7,351,750 分，实得 {cost_new}"
    assert px_cents == 845, f"成本价（分/股）应为 845，实得 {px_cents}"
    assert px_yuan == Decimal("8.4503"), f"成本价（元）应为 8.4503，实得 {px_yuan}"


def test_recheck_five_gates_passes_on_constructed_bars() -> None:
    """构造的日 K 必须真的能过五门，否则后续「条件①不过」的用例会失去对照。

    功能：先证明默认输入是「全过」的，用例破坏单项才有意义。

    参数：无。
    返回：无。
    异常：默认输入不过五门即断言失败。
    副作用：无。
    """
    ok, reason = recheck_five_gates(good_valuation(), make_bars())
    assert ok, f"默认构造的日 K 与估值应过五门，实得不过：{reason}"


def test_add_position_allowed_when_five_conditions_hold() -> None:
    """五条件全满足时允许加仓，且本批股数为整手、金额不超最紧上限。

    功能：正面对照。总资产 20 万元、预算 66,666.66 元、已投入 65,014.95 元，
    剩余额度 1,651.71 元 ≈ 165,171 分，850 分/股时只够一手（100 股）。

    参数：无。
    返回：无。
    异常：被拒或股数不是 100 的整数倍即断言失败。
    副作用：无。
    """
    decision = check()
    assert decision.allowed, f"五条件全满足应允许加仓，实得被拒：{decision.reason}"
    assert decision.qty == 100, f"剩余额度只够一手，实得 {decision.qty} 股"
    assert decision.qty % 100 == 0, f"股数必须是整手，实得 {decision.qty}"
    assert decision.cost_total_cents <= 165171, (
        f"含费成本 {decision.cost_total_cents} 分超出剩余额度 165,171 分"
    )


def test_right_long_rejects_add_position_on_held_code() -> None:
    """右长已持仓代码一律拒绝加仓（契约 §2.7① 硬禁止）。

    功能：`check_add_position` 对 `rightlong` 必须先分流拒绝，不进入五条件判定。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(trader_id="rightlong")
    assert not decision.allowed, "右长已持仓不得加仓（契约 §2.7①）"
    assert "不支持加仓" in decision.reason, (
        f"拒绝理由应点明账户不支持，实得 {decision.reason!r}"
    )


def test_right_trader_rejects_add_position_on_held_code() -> None:
    """右交已持仓代码一律拒绝加仓（契约 §2.7① 硬禁止）。

    功能：`check_add_position` 对 `right` 同样先分流拒绝。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(trader_id="right")
    assert not decision.allowed, "右交已持仓不得加仓（契约 §2.7①）"
    assert "不支持加仓" in decision.reason, (
        f"拒绝理由应点明账户不支持，实得 {decision.reason!r}"
    )


@pytest.mark.parametrize(
    ("trader_cls", "expected"),
    [(RightLongTrader, None), (RightTrader, None)],
)
def test_buy_returns_none_for_held_code_on_right_accounts(
    trader_cls: type, expected: None
) -> None:
    """`buy()` 对右长 / 右交的已持仓代码仍返回 None（行为面复核）。

    功能：
        契约 §2.7⑤ 行为表要求这两个账户「`buy()` 传入已持仓代码 → 返回 None」。
        即使把五条件全满足的输入喂进去，也必须被账户分流挡住。

    参数：
        trader_cls: 插件类。
        expected: 期望返回值（None）。

    返回：无。
    异常：返回了成交计划即断言失败。
    副作用：无。
    """
    trader = trader_cls()
    trader.conn = build_conn()
    plan = plan_buy(
        trader,
        Candidate(code="601398", name="工商银行", reason="用例"),
        as_of=date.fromisoformat(AS_OF_AFTER_SIX_DAYS),
        price_cents=850,
        cash_cents=2_000_000,
        total_asset_cents=20_000_000,
        held_codes=["601398"],
        holding=held_601398(),
        bars=make_bars(),
        valuation=good_valuation(),
        indicators=good_indicators(),
    )
    assert plan is expected, (
        f"{trader_cls.__name__} 对已持仓代码必须返回 None，实得 {plan}"
    )


def test_buy_allows_add_position_for_left_long() -> None:
    """`buy()` 对左长、五条件全满足时不再返回 None（Q-33 拍板后的新行为）。

    功能：
        契约 §2.7⑤ 行为表要求左长在五条件全满足时放行本批；返回值必须带
        `is_add_position=True` 与合并后成本，供落库时走「合并同一条 holding」。

    参数：无。
    返回：无。
    异常：返回 None 或缺字段即断言失败。
    副作用：无。
    """
    trader = LeftLongTrader()
    trader.conn = build_conn()
    plan = plan_buy(
        trader,
        Candidate(code="601398", name="工商银行", reason="用例"),
        as_of=date.fromisoformat(AS_OF_AFTER_SIX_DAYS),
        price_cents=850,
        cash_cents=2_000_000,
        total_asset_cents=20_000_000,
        held_codes=["601398"],
        holding=held_601398(),
        bars=make_bars(),
        valuation=good_valuation(),
        indicators=good_indicators(),
    )
    assert plan is not None, "左长五条件全满足时 buy() 不得返回 None（Q-33）"
    assert plan["is_add_position"] is True, "加仓成交计划必须带 is_add_position 标记"
    assert plan["qty_new"] == 7700 + int(plan["qty"]), (
        f"合并后股数应为原 7,700 股 + 本批 {plan['qty']} 股，实得 {plan['qty_new']}"
    )
    assert plan["cost_total_new_cents"] == 6501495 + int(plan["cost_total_cents"]), (
        "合并后含费总成本应为原成本 + 本批含费成本"
    )


def test_buy_rejects_add_position_without_holding() -> None:
    """已持仓但没传 `holding` 时必须 fail-closed 返回 None。

    功能：
        拿不到持仓股数与含费成本就无法做 §2.7③ 的成本重算，硬算等于编数。

    参数：无。
    返回：无。
    异常：仍然返回成交计划即断言失败。
    副作用：无。
    """
    trader = LeftLongTrader()
    trader.conn = build_conn()
    plan = plan_buy(
        trader,
        Candidate(code="601398", name="工商银行", reason="用例"),
        as_of=date.fromisoformat(AS_OF_AFTER_SIX_DAYS),
        price_cents=850,
        cash_cents=2_000_000,
        total_asset_cents=20_000_000,
        held_codes=["601398"],
    )
    assert plan is None, "已持仓但缺 holding 时必须返回 None（fail-closed）"


def test_gate_one_rejects_when_valuation_missing() -> None:
    """条件①：估值分位取不到即拒绝加仓。

    功能：门①数据缺失按不过处理，不当作 0% 蒙过。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(valuation=None)
    assert not decision.allowed, "估值分位取不到时不得加仓"
    assert "条件①" in decision.reason, f"拒绝理由应点明条件①，实得 {decision.reason!r}"


def test_gate_one_rejects_when_drop_not_deep_enough() -> None:
    """条件①：当日回撤不足 30% 即拒绝加仓（门②不过）。

    功能：把最后一日收盘抬到峰值的 80%，回撤只有 −20%，门②不成立。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(bars=make_bars(last_close_cents=800))
    assert not decision.allowed, "回撤只有 −20% 时门②不过，不得加仓"
    assert "门②" in decision.reason, f"拒绝理由应点明门②，实得 {decision.reason!r}"


def test_gate_one_rejects_when_fundamentals_missing() -> None:
    """条件①：四道基本面门槛取不到即拒绝加仓。

    功能：F2 需要 `deduct_q` / `deduct_qoq`，取不到时整条不过（fail-closed）。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(indicators=None)
    assert not decision.allowed, "财务指标取不到时不得加仓"
    assert "基本面门槛" in decision.reason, (
        f"拒绝理由应点明基本面门槛，实得 {decision.reason!r}"
    )


def test_gate_one_rejects_when_roe_below_limit() -> None:
    """条件①：F3 加权 ROE 低于 8% 即拒绝加仓。

    功能：把 `roe_w` 改成 5，F3 不成立。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    bad = good_indicators()
    bad["roe_w"] = "5"
    decision = check(indicators=bad)
    assert not decision.allowed, "ROE 5% 低于 8%，F3 不过，不得加仓"
    assert "F3" in decision.reason, f"拒绝理由应点明 F3，实得 {decision.reason!r}"


def test_gate_two_rejects_when_budget_exhausted() -> None:
    """条件②：累计投入已用满单只预算即拒绝加仓。

    功能：
        总资产 20 万元 → 预算 66,666.66 元；把持仓含费总成本抬到 6,700,000 分
        （67,000 元）即超出预算，条件②不成立。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    rich = held_601398()
    rich.cost_total_cents = 6_700_000
    decision = check(holding=rich)
    assert not decision.allowed, "累计投入超出单只预算时不得加仓"
    assert "条件②" in decision.reason, f"拒绝理由应点明条件②，实得 {decision.reason!r}"


def test_gate_three_rejects_on_fifth_trading_day() -> None:
    """条件③：上一批 2026-12-01，判定日 2026-12-07 只是第 5 个交易日，仍不可加。

    功能：契约 §2.7⑤ 样本明确「12-05/06 休市，12-07 是第 5 日」，第 6 个交易日才可加。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(as_of_text=AS_OF_FIFTH_DAY)
    assert not decision.allowed, "距上一批仅 5 个交易日时不得加仓（第 6 日才可）"
    assert "条件③" in decision.reason, f"拒绝理由应点明条件③，实得 {decision.reason!r}"


def test_gate_three_allows_on_sixth_trading_day() -> None:
    """条件③：上一批 2026-12-01，判定日 2026-12-08 是第 6 个交易日，可加。

    功能：与上一条构成正反对照，证明批间距口径是「> 5 个交易日」而不是「>= 5」。

    参数：无。
    返回：无。
    异常：被拒即断言失败。
    副作用：无。
    """
    decision = check(as_of_text=AS_OF_AFTER_SIX_DAYS)
    assert decision.allowed, f"距上一批 6 个交易日应可加仓，实得被拒：{decision.reason}"


def test_gate_four_rejects_when_per_batch_cap_too_small() -> None:
    """条件④：可用额度不足一手时拒绝加仓。

    功能：把现金压到 50,000 分（500 元），850 分/股连一手（85,000 分）都买不到。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    decision = check(cash_cents=50_000)
    assert not decision.allowed, "现金不足一手时不得加仓"
    assert "条件④" in decision.reason, f"拒绝理由应点明条件④，实得 {decision.reason!r}"


def test_gate_five_rejects_when_total_cap_reached() -> None:
    """条件⑤：累计投入已达总资产 1/3 上限时拒绝加仓。

    功能：
        条件②与⑤的上限来源不同——② 用**建仓当时**的单只预算，⑤ 用**当前**
        总资产 1/3。真实场景里建仓后总资产下跌，⑤会先于②触顶，此时必须报⑤
        而不是报②。这里把预算显式给到 7,000,000 分（条件②不成立），
        总资产压到 19,500,000 分 → 上限 6,500,000 分，而持仓含费总成本已是
        6,501,495 分，条件⑤不成立。

    参数：无。
    返回：无。
    异常：被放行或报成条件②即断言失败。
    副作用：无。
    """
    decision = check(total_asset_cents=19_500_000, budget_cents=7_000_000)
    assert not decision.allowed, "累计投入已达总资产 1/3 上限时不得加仓"
    assert "条件⑤" in decision.reason, f"拒绝理由应点明条件⑤，实得 {decision.reason!r}"


def test_forbidden_when_sold_same_day() -> None:
    """禁止项：同一标的当日已有卖出，不得再买（左长手册第 12.2 条）。

    功能：在判定日写一笔卖出，验证加仓被拒且理由点明「当日已有卖出」。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    conn = build_conn(sell_today=AS_OF_AFTER_SIX_DAYS)
    decision = check(conn=conn)
    assert not decision.allowed, "同一标的当日既买又卖必须禁止"
    assert "当日已有卖出" in decision.reason, (
        f"拒绝理由应点明当日已卖出，实得 {decision.reason!r}"
    )


def test_forbidden_when_ma60_deviation_exceeds_limit() -> None:
    """禁止项：距 MA60 正乖离超过 30% 不得加仓。

    功能：
        用 `make_bars_high_deviation()` 造一份「五门全过、但末根比 MA60 高 36.8%」
        的序列（构造约束见该函数 docstring），验证被拒且理由点明 MA60，
        并显式断言它确实过了五门——否则这条用例会退化成在测门②。

    参数：无。
    返回：无。
    异常：被放行或理由不含 MA60 即断言失败。
    副作用：无。
    """
    bars = make_bars_high_deviation()
    ok, reason = recheck_five_gates(good_valuation(), bars)
    assert ok, f"本用例的日 K 必须能过五门，否则测不到 MA60 禁止项：{reason}"
    deviation = addposition._ma60_deviation(bars)
    assert deviation is not None and deviation > Decimal("0.30"), (
        f"构造的日 K 乖离应超过 30%，实得 {deviation}"
    )
    decision = check(bars=bars)
    assert not decision.allowed, "距 MA60 正乖离超 30% 时不得加仓"
    assert "MA60" in decision.reason, (
        f"拒绝理由应点明 MA60 乖离，实得 {decision.reason!r}"
    )


def test_add_position_requires_connection() -> None:
    """连接未注入时拒绝加仓，不许静默当作「没有上一批」。

    功能：`check_ban_period` 同款约束——缺连接要显式拒绝而不是返回 False。

    参数：无。
    返回：无。
    异常：被放行即断言失败。
    副作用：无。
    """
    raw = addposition.check_add_position(
        trader_id="leftlong",
        holding=held_601398(),
        as_of=date.fromisoformat(AS_OF_AFTER_SIX_DAYS),
        price_cents=850,
        cash_cents=2_000_000,
        total_asset_cents=20_000_000,
        bars=make_bars(),
        valuation=good_valuation(),
        indicators=good_indicators(),
        conn=None,
    )
    assert not raw.allowed, "连接为 None 时必须拒绝加仓"
    assert "连接未注入" in raw.reason, f"拒绝理由应点明连接缺失，实得 {raw.reason!r}"


def test_last_buy_cost_total_picks_latest_row_not_sum() -> None:
    """条件④ 的基数只取**最近一笔**买入，不求和、不取最大。

    功能：
        契约 `trader-contracts.md:451` 条件④ 的数据来源是「`trade` 表上一笔
        `side='买入'` 的 `cost_total_cents`」。这里造三笔买入，金额分别是
        `2,133,334`（桩里那笔）、`500,000`、`777,777`，**最后一笔 777,777 既
        不是最大值也不是最小值**：`SUM`=3,411,111、`max`=2,133,334、
        `min`=500,000，三种错法都取不到 777,777，用例必红。

    参数：无。
    返回：无。
    异常：取到的数不等于最后一笔金额即断言失败。
    副作用：仅内存。
    """
    conn = build_conn(
        extra_buys=(("2026-12-02", 100, 500_000), ("2026-12-03", 200, 777_777)),
    )
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got == 777_777, (
        f"应取最后一笔买入的 777,777 分，实得 {got}；"
        f"若实现写成 SUM / max / min，这里就会不等于该值"
    )


def test_last_buy_cost_total_ignores_future_rows() -> None:
    """判定日之后的买入不得进入基数（否则会读到未来）。

    功能：
        最后一笔买入写在 `as_of` 之后（`2026-12-09`，交易日历里排第 8 日），
        金额取一个与桩里那笔明显不同的值 999,999。实现带 `trade_date <= as_of`
        时它被排除，基数仍是 `2026-12-01` 那笔；漏掉该条件就会取到 999,999。

    参数：无。
    返回：无。
    异常：读到未来那笔即断言失败。
    副作用：仅内存。
    """
    conn = build_conn(extra_buys=(("2026-12-09", 300, 999_999),))
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got == LAST_BUY_COST_TOTAL_CENTS, (
        f"判定日之后的买入必须排除，应得 {LAST_BUY_COST_TOTAL_CENTS} 分，实得 {got}"
    )


def test_last_buy_cost_total_only_counts_buy_side() -> None:
    """只认 `side='买入'`：同日卖出不得被当成上一批买入。

    功能：
        在 `as_of` 当日写一笔卖出。若实现漏了 `side` 过滤，会取到这笔卖出
        （它的 `cost_total_cents` 是 NULL）→ 返回 None → 后续 fail-closed。

    参数：无。
    返回：无。
    异常：返回 None 或取到卖出那笔即断言失败。
    副作用：仅内存。
    """
    conn = build_conn(sell_today=AS_OF_AFTER_SIX_DAYS)
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got == LAST_BUY_COST_TOTAL_CENTS, (
        f"同日卖出不该被当成上一批买入，应得 {LAST_BUY_COST_TOTAL_CENTS} 分，实得 {got}"
    )


def test_last_buy_cost_total_returns_none_when_column_null() -> None:
    """该列为 NULL 时返回 None（由调用方 fail-closed），不许静默当 0 或累计。

    参数：无。
    返回：无。
    异常：返回非 None 即断言失败。
    副作用：仅内存。
    """
    conn = build_conn(last_buy_cost_total_cents=None)
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got is None, f"该列为 NULL 时必须返回 None，实得 {got}"


def test_last_buy_cost_total_returns_none_when_non_positive() -> None:
    """该列非正时返回 None（<=0 无法做 80% 递减）。

    参数：无。
    返回：无。
    异常：返回非 None 即断言失败。
    副作用：仅内存。
    """
    conn = build_conn(last_buy_cost_total_cents=0)
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got is None, f"该列非正时必须返回 None，实得 {got}"


def test_last_buy_cost_total_same_day_multiple_buys_takes_last_inserted() -> None:
    """同日多笔买入时取 **id 最大**（最后录入）那笔，不取 SUM、不取 max、不取 min。

    功能：
        契约条件④ 说「上一笔」，同日多笔时唯一可判定的顺序是录入顺序（id）。
        这里同一天 `2026-12-01` 写三笔，金额 `9,000,000` / `100,000` / `5,000,000`，
        **最后录入的 5,000,000 既非最大也非最小**：`SUM`=14,100,000、
        `max`=9,000,000、`min`=100,000，三种错法全部取不到正确值。

    参数：无。
    返回：无。
    异常：取到的数不等于最后一笔（5,000,000）即断言失败。
    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(ADD_SCHEMA_SQL)
    # 同一天三笔，插入顺序 9,000,000 → 100,000 → 5,000,000，最后一笔居中
    for cost in (9_000_000, 100_000, 5_000_000):
        conn.execute(
            "INSERT INTO trade (account_id, code, side, qty, cost_total_cents, trade_date)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("leftlong", "601398", "买入", 100, cost, LAST_BATCH_DAY),
        )
    conn.executemany(
        "INSERT INTO bar (kind, code, trade_date) VALUES ('daily', '601398', ?)",
        [(day,) for day in TRADING_DAYS],
    )
    conn.commit()
    try:
        got = addposition._last_buy_cost_total(
            conn, "leftlong", "601398", AS_OF_AFTER_SIX_DAYS
        )
    finally:
        conn.close()
    assert got == 5_000_000, (
        f"同日多笔应取最后录入的 5,000,000 分，实得 {got}"
        f"（SUM=14,100,000 / max=9,000,000 / min=100,000 均非「上一笔」语义）"
    )
