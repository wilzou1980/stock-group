"""W63 独立验证：Q-35 条件④ 递减基数「累计成本 → 上一批实际成交金额」修复。

功能：
    测试工程师独立复验后端开发工程师 W59/W61 的修复，按契约原文自造场景，
    不沿用开发回执中的任何数字。覆盖派工单要求：
      - 用自造的码 / 日期 / 金额跑出「契约口径」与「缺陷口径」两个对照数，
        证明现在走的是前者（正确取最近一笔）；
      - 走 check_add_position 真实调用链，钉住 W57 原缺陷位置（传参口径）；
      - fail-closed：取不到基数时拒绝加仓，不许退化成累计成本；
      - 取数只认 side='买入' 且 trade_date <= as_of。

    本文件新建、只属测试工程师（C-01）。不改任何 `stockgroup/` 源码，
    不改开发写的 `test_add_position.py` / `test_add_position_call_chain.py`。

参数：无。
返回：无。
异常：断言失败即 AssertionError。
副作用：只用 :memory: 库，不落盘。
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

sys.path.insert(0, r"D:\AI文档\软件开发")
sys.path.insert(0, r"D:\AI文档\软件开发\tests\unit")

import test_add_position as tap  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup.account.models import SIDE_BUY, Holding
from stockgroup.traders import addposition

# ---- 自造场景（不用开发回执里的码 601398 / 金额 6,666,667 等）----
ACCOUNT = "leftlong"
CODE = "000001"  # 自造码：平安银行
TOTAL_ASSET_CENTS = 90_000_000  # 自造总资产 90 万元（分）
BUDGET = addposition._budget_cents(TOTAL_ASSET_CENTS)  # 预算 = 1/3 = 30,000,000
AS_OF = date(2026, 9, 18)  # 自造判定日
AS_OF_TEXT = "2026-09-18"
PRICE_CENTS = 100

# 自造三笔买入：(成交日, 含费成交金额分, 股数)
# 最近一笔 4,000,000 刻意居中（max=6,000,000 / min=2,000,000 / SUM=12,000,000），
# 让 SUM / max / min 三种错法都取不到它。
TRADES: tuple[tuple[str, int, int], ...] = (
    ("2026-09-02", 6_000_000, 60_000),
    ("2026-09-08", 2_000_000, 20_000),
    ("2026-09-10", 4_000_000, 40_000),  # 最近一笔 = 契约基数
)
LAST_BUY = 4_000_000
CUMULATIVE = 12_000_000
QUARANTINE = (
    "2026-09-01",
    "2026-09-02",
    "2026-09-03",
    "2026-09-04",
    "2026-09-07",
    "2026-09-08",
    "2026-09-09",
    "2026-09-10",
    "2026-09-11",
    "2026-09-14",
    "2026-09-15",
    "2026-09-16",
    "2026-09-17",
    "2026-09-18",
)


def _cents(value: Decimal) -> int:
    """四舍五入到整数分（禁用内置 round()）。

    参数：
        value: Decimal 金额。
    返回：整数分。
    异常：无。
    副作用：无。
    """
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def build_conn(
    trades: tuple[tuple[str, int, int, str], ...] | None = None,
) -> sqlite3.Connection:
    """建含 trade 与 bar 的内存库；trades 默认用本文件的自造三笔。

    参数：
        trades: (成交日, 含费金额分, 股数, side) 元组；None 用默认三笔买入。
            传入顺序即 id 顺序，用于表达「最近一笔」。
    返回：已提交的连接。
    异常：建表失败抛 sqlite3.Error。
    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE trade ("
        " id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,"
        " side TEXT NOT NULL, qty INTEGER NOT NULL, cost_total_cents INTEGER,"
        " trade_date TEXT NOT NULL);"
        "CREATE TABLE bar (kind TEXT NOT NULL, code TEXT NOT NULL, trade_date TEXT NOT NULL);"
    )
    rows = trades or tuple((d, c, q, SIDE_BUY) for d, c, q in TRADES)
    for day, cost, qty, side in rows:
        conn.execute(
            "INSERT INTO trade (account_id,code,side,qty,cost_total_cents,trade_date)"
            " VALUES (?,?,?,?,?,?)",
            (ACCOUNT, CODE, side, qty, cost, day),
        )
    conn.executemany(
        "INSERT INTO bar VALUES ('daily',?,?)", [(CODE, d) for d in QUARANTINE]
    )
    conn.commit()
    return conn


def held(qty: int, cost_total: int) -> Holding:
    """造在手持仓（成本价 = 累计成本/股数，止损价压低不干扰判定）。

    参数：
        qty: 累计股数。
        cost_total: 累计含费成本（分）。
    返回：Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id=ACCOUNT,
        code=CODE,
        name="平安银行",
        qty=qty,
        cost_total_cents=cost_total,
        cost_px_cents=cost_total // qty,
        stop_price_cents=300,
        buy_date="2026-09-02",
    )


def check(conn: sqlite3.Connection, holding: Holding) -> Any:
    """按五条件全满足的默认输入调一次真实加仓判定。

    参数：
        conn: 数据连接。
        holding: 在手持仓。
    返回：AddPositionDecision。
    异常：无。
    副作用：只读连接。
    """
    return addposition.check_add_position(
        trader_id=ACCOUNT,
        holding=holding,
        as_of=AS_OF,
        price_cents=PRICE_CENTS,
        cash_cents=TOTAL_ASSET_CENTS,
        total_asset_cents=TOTAL_ASSET_CENTS,
        bars=tap.make_bars(),
        valuation=tap.good_valuation(),
        indicators=tap.good_indicators(),
        conn=conn,
        budget_cents=BUDGET,
    )


def test_two_caps_contrast_with_own_scenario() -> None:
    """自造场景跑出两个对照数，证明实现走的是契约口径（最近一笔×80%）。

    契约口径 = 4,000,000 × 0.8 = 3,200,000 分；
    缺陷口径 = 12,000,000（累计）× 0.8 = 9,600,000 分（本场景 < 预算÷3=10,000,000，
    不被保险项卡住，两个对照数可直接比）。
    """
    conn = build_conn()
    try:
        last = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
        contract_cap = addposition.per_batch_cap_cents(BUDGET, LAST_BUY)
        wrong_cap = addposition.per_batch_cap_cents(BUDGET, CUMULATIVE)
        dec = check(conn, held(120_000, CUMULATIVE))
    finally:
        conn.close()

    assert last == LAST_BUY, f"应取最近一笔 {LAST_BUY} 分，实得 {last}"
    assert contract_cap == 3_200_000, f"契约口径应为 3,200,000 分，实得 {contract_cap}"
    assert wrong_cap == 9_600_000, f"缺陷口径应为 9,600,000 分，实得 {wrong_cap}"
    assert wrong_cap > contract_cap, "累计口径必须更宽——这正是 W57 抓到的缺陷方向"
    assert dec.allowed, f"五条件全满足应允许加仓，实得拒绝：{dec.reason}"
    assert dec.cost_total_cents <= contract_cap, (
        f"实买含费 {dec.cost_total_cents} 分超过契约上限 {contract_cap} 分"
    )


def test_last_buy_is_latest_mid_value_not_sum_max_min() -> None:
    """最近一笔居中（非 SUM/max/min），三种错法都取不到——取数口径反证。

    三笔 6,000,000 / 2,000,000 / 4,000,000：最近 4,000,000，
    SUM=12,000,000、max=6,000,000、min=2,000,000，全不等于 4,000,000。
    """
    conn = build_conn()
    try:
        got = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
    finally:
        conn.close()
    assert got == LAST_BUY, f"应取最近一笔 {LAST_BUY} 分，实得 {got}"
    assert got != CUMULATIVE, "取成 SUM（累计）即错"
    assert got != 6_000_000, "取成 max 即错"
    assert got != 2_000_000, "取成 min 即错"


def test_call_chain_passes_last_batch_not_cumulative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """钉住 W57 原缺陷位置：per_batch_cap_cents 第二参数须是上一批而非累计。

    用 spy 捕获 check_add_position 传给 per_batch_cap_cents 的基数，
    期望 4,000,000（上一批实际成交），不是 12,000,000（累计成本）。
    """
    original = addposition.per_batch_cap_cents
    captured: dict[str, int] = {}

    def spy(budget_cents: int, last_batch_cost_total_cents: int) -> int:
        captured["last"] = last_batch_cost_total_cents
        return original(budget_cents, last_batch_cost_total_cents)

    monkeypatch.setattr(addposition, "per_batch_cap_cents", spy)
    conn = build_conn()
    try:
        dec = check(conn, held(120_000, CUMULATIVE))
    finally:
        conn.close()

    assert dec.allowed
    assert captured.get("last") == LAST_BUY, (
        f"check_add_position 应传上一批金额 {LAST_BUY} 分给递减函数，"
        f"实传 {captured.get('last')} 分"
    )


def test_fail_closed_when_last_buy_null() -> None:
    """最近一笔 cost_total_cents 为 NULL → 拒绝加仓，不退回累计成本。

    两笔：第一笔 6,000,000，最近一笔 NULL。若实现用 SUM/max/min 兜底会
    拿到非 None 而放行，用例即红。
    """
    conn = build_conn(
        (
            ("2026-09-02", 6_000_000, 60_000, SIDE_BUY),
            (
                "2026-09-10",
                -1,
                40_000,
                SIDE_BUY,
            ),  # -1 在本脚本写成 NULL 需特殊处理，见下
        )
    )
    try:
        # 直接把最近一笔改成 NULL
        conn.execute(
            "UPDATE trade SET cost_total_cents = NULL WHERE trade_date = '2026-09-10'"
        )
        conn.commit()
        got = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
        dec = check(conn, held(100_000, CUMULATIVE))
    finally:
        conn.close()
    assert got is None, f"NULL 应返回 None，实得 {got}"
    assert not dec.allowed, "基数缺失时必须拒绝加仓"
    assert "条件④" in dec.reason, f"拒绝理由须指明条件④，实得 {dec.reason!r}"


def test_fail_closed_when_last_buy_nonpositive() -> None:
    """最近一笔金额 ≤ 0 → 同样拒绝加仓。"""
    conn = build_conn(
        (
            ("2026-09-02", 6_000_000, 60_000, SIDE_BUY),
            ("2026-09-10", 0, 40_000, SIDE_BUY),
        )
    )
    try:
        got = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
        dec = check(conn, held(100_000, CUMULATIVE))
    finally:
        conn.close()
    assert got is None, f"非正金额应返回 None，实得 {got}"
    assert not dec.allowed, "基数非正时必须拒绝加仓"


def test_future_buy_excluded() -> None:
    """判定日之后的买入不得当基数（trade_date <= as_of）。"""
    conn = build_conn(
        (
            ("2026-09-02", 6_000_000, 60_000, SIDE_BUY),
            ("2026-09-10", 4_000_000, 40_000, SIDE_BUY),
            ("2026-09-20", 99_999_999, 99_000, SIDE_BUY),  # 未来
        )
    )
    try:
        got = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
    finally:
        conn.close()
    assert got == LAST_BUY, f"未来买入应排除，基数应为 {LAST_BUY}，实得 {got}"


def test_only_buy_side_counted() -> None:
    """只认 side='买入'：最近的一笔卖出不得当基数。"""
    conn = build_conn(
        (
            ("2026-09-02", 6_000_000, 60_000, SIDE_BUY),
            ("2026-09-10", 4_000_000, 40_000, SIDE_BUY),
            ("2026-09-15", 99_999_999, 99_000, "卖出"),
        )
    )
    try:
        got = addposition._last_buy_cost_total(conn, ACCOUNT, CODE, AS_OF_TEXT)
    finally:
        conn.close()
    assert got == LAST_BUY, f"卖出不得当基数，应为 {LAST_BUY}，实得 {got}"
