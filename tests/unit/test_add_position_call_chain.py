"""W59 调用链回归：第 3 批上限必须取「上一批实际成交金额」，不是累计成本。

功能：
    钉住契约 `trader-contracts.md:451` 条件④ 的数据来源原文——
    「`trade` 表上一笔 `side='买入'` 的 `cost_total_cents`」。

    W54 的实现传的是 `holding.cost_total_cents`（累计含费成本），W57 独立验证
    抓到这处缺陷：累计成本 ×0.8 会**随批数增加越算越松**，方向与「逐批递减」
    正好相反。本文件走 `check_add_position` 的**真实调用链**（不是只测纯函数），
    因此能拦住「纯函数算对了、调用点传错」这一类错。

    本文件**自足**：自己建带完整 `trade` 表（列名对齐
    `stockgroup/data/migrations/003_建成交与持仓表.sql`）的内存库，不依赖
    `test_add_position.build_conn` 的桩结构——那个桩只有五列、没有
    `cost_total_cents`，承载不了条件④ 的基数。

参数：无。
返回：无。
异常：断言失败即 AssertionError。
副作用：只用 :memory: 库。
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# 复用同目录已有的、能过 L_S 五门的 bars/valuation/indicators 构造器（只读引用）
sys.path.insert(0, r"D:\AI文档\软件开发\tests\unit")

import test_add_position as tap  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup import config
from stockgroup.account.models import SIDE_BUY, Holding
from stockgroup.traders import addposition

# 总资产 20 万元（分）
TOTAL_ASSET_CENTS: int = 20_000_000

# 与 003 迁移一致的 trade 表（只列本用例用得到的列）
TRADE_SCHEMA_SQL: str = """
CREATE TABLE trade (
    id                INTEGER PRIMARY KEY,
    account_id        TEXT NOT NULL,
    code              TEXT NOT NULL,
    name              TEXT NOT NULL DEFAULT '',
    side              TEXT NOT NULL,
    qty               INTEGER NOT NULL,
    price_raw_cents   INTEGER NOT NULL DEFAULT 0,
    cost_total_cents  INTEGER,
    net_proceeds_cents INTEGER,
    fee_cents         INTEGER NOT NULL DEFAULT 0,
    tax_cents         INTEGER NOT NULL DEFAULT 0,
    trade_date        TEXT NOT NULL,
    op_type           TEXT NOT NULL DEFAULT '买入',
    reason            TEXT NOT NULL DEFAULT ''
);
CREATE TABLE bar (
    kind        TEXT NOT NULL,
    code        TEXT NOT NULL,
    trade_date  TEXT NOT NULL
);
"""


def _cents(value: Decimal) -> int:
    """按四舍五入到分取整（禁用内置 round()）。

    参数：
        value: 待取整的金额。
    返回：整数分。
    异常：无。
    副作用：无。
    """
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _batch_cost(first_batch_cents: int) -> int:
    """按 80% 递减算下一批上限（含费口径改为成交额，仅用于造数）。

    参数：
        first_batch_cents: 上一批金额（分）。
    返回：下一批上限（分）。
    异常：无。
    副作用：无。
    """
    return _cents(Decimal(first_batch_cents) * config.ADD_POSITION_DECAY_RATIO)


def build_conn(
    batches: list[tuple[int, str, int | None]],
) -> sqlite3.Connection:
    """建一个含若干笔买入的内存库。

    功能：
        每项是 (股数, 成交日, 含费成交金额)；金额为 None 则写 NULL。
        最后一项即「上一批」，其金额就是条件④ 要求的递减基数。
        前面的批次必须带上**真实金额**——否则「SUM 全部买入」这种错法算出来的
        基数会偏小，用例就守不住调用点（W59 初版踩过：首批写成 1 分，反向对照
        仍全绿）。

    参数：
        batches: 依次插入的买入 (qty, trade_date, cost_total_cents)。

    返回：已提交的连接。

    异常：建表失败抛 sqlite3.Error。

    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(TRADE_SCHEMA_SQL)
    for qty, day, cost in batches:
        conn.execute(
            "INSERT INTO trade (account_id, code, side, qty, cost_total_cents,"
            " trade_date, op_type, reason) VALUES (?, ?, ?, ?, ?, ?, ?, '')",
            ("leftlong", "601398", SIDE_BUY, qty, cost, day, SIDE_BUY),
        )
    conn.executemany(
        "INSERT INTO bar (kind, code, trade_date) VALUES ('daily', '601398', ?)",
        [(day,) for day in tap.TRADING_DAYS],
    )
    conn.commit()
    return conn


def _held(qty: int, cost_total_cents: int) -> Holding:
    """造「前两批已合并」的持仓。

    功能：
        成本价为累计成本除股数，止损价压到 800 分不干扰判定。

    参数：
        qty: 累计股数。
        cost_total_cents: 累计含费成本（分）。

    返回：Holding 实例。

    异常：无。

    副作用：无。
    """
    return Holding(
        account_id="leftlong",
        code="601398",
        name="工商银行",
        qty=qty,
        cost_total_cents=cost_total_cents,
        cost_px_cents=_cents(Decimal(cost_total_cents) / Decimal(qty)),
        stop_price_cents=800,
        buy_date="2026-11-01",
    )


def _check(conn: sqlite3.Connection, held: Holding, budget_cents: int) -> Any:
    """按「五条件全满足」的默认输入调一次加仓判定。

    参数：
        conn: 数据连接。
        held: 在手持仓。
        budget_cents: 单只预算（分）。

    返回：AddPositionDecision。

    异常：无。

    副作用：只读连接。
    """
    return addposition.check_add_position(
        trader_id="leftlong",
        holding=held,
        as_of=date.fromisoformat(tap.AS_OF_AFTER_SIX_DAYS),
        price_cents=100,
        cash_cents=TOTAL_ASSET_CENTS,
        total_asset_cents=TOTAL_ASSET_CENTS,
        bars=tap.make_bars(),
        valuation=tap.good_valuation(),
        indicators=tap.good_indicators(),
        conn=conn,
        budget_cents=budget_cents,
    )


def test_third_batch_cap_uses_last_batch_not_cumulative() -> None:
    """第 3 批上限 = 上一批（第 2 批）实际成交金额 × 80%，不是累计 × 80%。

    功能：
        契约 `trader-contracts.md:451` 条件④ 的数据来源逐字是「`trade` 表上一笔
        `side='买入'` 的 `cost_total_cents`」。造两批真实买入：
        首批 2,666,667 分、第 2 批 2,133,334 分，持仓累计 4,800,001 分，
        断言第 3 批实际含费成本 ≤ 2,133,334 × 0.8 = 1,706,667 分。

        若实现误用累计（4,800,001 × 0.8 = 2,222,222），实际可买会到 1,700,510 分
        的成交额口径、含费 1,700,510 分，突破 1,706,667 这条线（见反向对照）。

    参数：无。
    返回：无。
    异常：上限取错或超限即断言失败。
    副作用：仅内存。
    """
    budget = addposition._budget_cents(TOTAL_ASSET_CENTS)
    first = addposition.first_batch_budget_cents(budget)
    second = _batch_cost(first)
    cumulative = first + second

    conn = build_conn([(26_600, "2026-11-30", first), (21_333, "2026-12-01", second)])
    try:
        decision = _check(conn, _held(26_600 + 21_333, cumulative), budget)
    finally:
        conn.close()

    contract_cap = _batch_cost(second)
    assert decision.allowed, f"五条件全满足时应允许加仓，实得拒绝：{decision.reason}"
    assert decision.cost_total_cents <= contract_cap, (
        f"第 3 批含费成本 {decision.cost_total_cents} 分超过契约上限 {contract_cap} 分"
        f"（= 上一批 {second} × 0.8）；若实现误用累计 {cumulative}，上限会被放宽到"
        f" {_batch_cost(cumulative)} 分"
    )


def test_third_batch_cap_is_strictly_below_cumulative_formula() -> None:
    """用数值把「累计口径」与「上一批口径」的差异钉死：两者必须不等且累计更宽。

    功能：
        纯函数层对照，证明两个基数算出来的上限确实差 515,555 分。
        这条不依赖数据库，用来在回执里逐位引用。

    参数：无。
    返回：无。
    异常：两者相等即断言失败（说明用例构造失去意义）。
    副作用：无。
    """
    budget = addposition._budget_cents(TOTAL_ASSET_CENTS)
    first = addposition.first_batch_budget_cents(budget)
    second = _batch_cost(first)
    cumulative = first + second
    contract_cap = addposition.per_batch_cap_cents(budget, second)
    wrong_cap = addposition.per_batch_cap_cents(budget, cumulative)
    assert contract_cap == 1_706_667, (
        f"上一批口径应为 1,706,667 分，实得 {contract_cap}"
    )
    assert wrong_cap == 2_222_222, f"累计口径应为 2,222,222 分，实得 {wrong_cap}"
    assert wrong_cap > contract_cap, "累计口径必须更宽（这正是 W57 抓到的缺陷方向）"


def test_missing_last_batch_amount_fails_closed() -> None:
    """最近一笔买入的 `cost_total_cents` 为 NULL 时拒绝加仓，不退回累计成本。

    功能：
        契约要求基数取自成交记录。拿不到就只能拒绝——用累计成本兜底等于
        在数据缺口上静默放宽风控，那正是 W57 的缺陷路径。

    参数：无。
    返回：无。
    异常：允许加仓或异常逃逸即断言失败。
    副作用：仅内存。
    """
    budget = addposition._budget_cents(TOTAL_ASSET_CENTS)
    first = addposition.first_batch_budget_cents(budget)
    second = _batch_cost(first)
    conn = build_conn([(26_600, "2026-11-30", first), (21_333, "2026-12-01", None)])
    try:
        decision = _check(conn, _held(26_600 + 21_333, first + second), budget)
    finally:
        conn.close()
    assert not decision.allowed, "上一批金额缺失时必须拒绝加仓，不许用累计成本兜底"
    assert "条件④" in decision.reason, (
        f"拒绝理由应指明是条件④ 取不到基数，实得 {decision.reason!r}"
    )


def test_negative_last_batch_amount_fails_closed() -> None:
    """最近一笔买入的 `cost_total_cents` ≤ 0 时同样拒绝。

    功能：`<= 0` 无法做 80% 递减（会得 0 或负数），按缺失处理。

    参数：无。
    返回：无。
    异常：允许加仓即断言失败。
    副作用：仅内存。
    """
    budget = addposition._budget_cents(TOTAL_ASSET_CENTS)
    first = addposition.first_batch_budget_cents(budget)
    second = _batch_cost(first)
    conn = build_conn([(26_600, "2026-11-30", first), (21_333, "2026-12-01", 0)])
    try:
        decision = _check(conn, _held(26_600 + 21_333, first + second), budget)
    finally:
        conn.close()
    assert not decision.allowed, "上一批金额非正时必须拒绝加仓"


def test_removal_of_earlier_batch_does_not_affect_base() -> None:
    """只认最近一笔：首批带真实金额也不进基数，证明实现不是 SUM。

    功能：
        首批写真实金额 `first`（2,666,667），第 2 批写 `second`（2,133,334）。
        若实现误用 `SUM(全部买入)`，基数会变成 `first + second = 4,800,001`，
        上限被放宽到 2,222,222 分，本用例的实际含费成本就会越过
        `second × 0.8 = 1,706,667` 这条线并转红。

    参数：无。
    返回：无。
    异常：基数取成累计即断言失败。
    副作用：仅内存。
    """
    budget = addposition._budget_cents(TOTAL_ASSET_CENTS)
    first = addposition.first_batch_budget_cents(budget)
    second = _batch_cost(first)
    conn = build_conn([(26_600, "2026-11-30", first), (21_333, "2026-12-01", second)])
    try:
        decision = _check(conn, _held(26_600 + 21_333, first + second), budget)
    finally:
        conn.close()
    contract_cap = _batch_cost(second)
    assert decision.allowed, f"应允许加仓，实得拒绝：{decision.reason}"
    assert decision.cost_total_cents <= contract_cap, (
        f"基数应只取最近一笔 {second} 分，实得含费成本 {decision.cost_total_cents} 分"
        f"（上限 {contract_cap} 分）"
    )
