"""`trader` 子命令取数与算账层的用例（`stockgroup/cli/trader_run.py`）。

功能：
    把「读账户 → 流水重放 → 当天/前一日总资产 → 四等式」这条链上每一处**易错口径**
    都钉成断言，尤其三个最容易写错又最难从结果看出来的点：
    ① 现金必须按流水重放，不能直接用 `account.cash_cents`；
    ② 持仓必须按流水重放，不能直接用 `holding` 表（该表只存当前一份）；
    ③ 前一日必须是「真正的上一交易日」，不是 `as_of` 减一天。
    另测两道 fail-closed：缺表、缺账户行都必须抛，不许静默造默认值。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 `:memory:` 内存库里建表写行，不落盘、不碰 `data/stockgroup.db`。

依据：`contracts/cli-contracts.md` 命令 6、`trader-contracts.md` §2.6 四等式与 §2.4 禁买期、
      `spec.md` FR-142/FR-144/FR-158。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from stockgroup.cli import trader_run
from stockgroup.errors import GateFailure

# 本金 20 万（分），三账户一律
PRINCIPAL_CENTS: int = 20_000_000

# 2026-12 的真实交易日历（12-05/06 为周末休市），用于造「前一日」场景
TRADING_DAYS: tuple[str, ...] = (
    "2026-11-30",
    "2026-12-01",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
)

# 最小库脚本：列定义对齐 003 迁移的 trade / holding 两张表，
# bar 只留交易日历要用的三列（kind / code / trade_date），account 给四列取值即可。
SCHEMA_SQL: str = """
CREATE TABLE account (
    id              TEXT PRIMARY KEY,
    trader          TEXT    NOT NULL,
    principal_cents INTEGER NOT NULL,
    cash_cents      INTEGER NOT NULL
);
CREATE TABLE trade (
    id                 INTEGER PRIMARY KEY,
    account_id         TEXT    NOT NULL,
    code               TEXT    NOT NULL,
    name               TEXT    NOT NULL,
    side               TEXT    NOT NULL,
    qty                INTEGER NOT NULL,
    price_raw_cents    INTEGER NOT NULL,
    cost_total_cents   INTEGER,
    net_proceeds_cents INTEGER,
    fee_cents          INTEGER NOT NULL,
    tax_cents          INTEGER NOT NULL,
    trade_date         TEXT    NOT NULL,
    op_type            TEXT    NOT NULL,
    reason             TEXT    NOT NULL
);
CREATE TABLE holding (
    id               INTEGER PRIMARY KEY,
    account_id       TEXT    NOT NULL,
    code             TEXT    NOT NULL,
    name             TEXT    NOT NULL,
    qty              INTEGER NOT NULL,
    cost_total_cents INTEGER NOT NULL,
    cost_px_cents    INTEGER NOT NULL,
    stop_price_cents INTEGER NOT NULL,
    buy_date         TEXT    NOT NULL
);
CREATE TABLE bar (
    kind       TEXT NOT NULL,
    code       TEXT NOT NULL,
    trade_date TEXT NOT NULL
);
"""


def build_conn() -> sqlite3.Connection:
    """建一个装好四张表与交易日历的内存库。

    功能：
        交易日历按 `TRADING_DAYS` 逐日写一行 `kind='daily'` 的 `bar`，
        代码固定 `000000`（日历查询不按 code 过滤，写什么码不影响结果）；
        另写一行 `kind='index'` 的干扰项，证明「日历只认 kind='daily'」。

    参数：无。

    返回：已提交的连接（`row_factory` 设成 `sqlite3.Row`，与 `db.connect` 一致）。

    异常：建表失败时抛 `sqlite3.Error`。

    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    for day in TRADING_DAYS:
        conn.execute(
            "INSERT INTO bar (kind, code, trade_date) VALUES ('daily', '000000', ?)",
            (day,),
        )
    conn.execute(
        "INSERT INTO bar (kind, code, trade_date) VALUES ('index', '000001', '2026-12-05')"
    )
    conn.execute(
        "INSERT INTO account (id, trader, principal_cents, cash_cents)"
        " VALUES ('rightlong', '右侧长期持有交易员', ?, ?)",
        (PRINCIPAL_CENTS, 1),  # 故意写 1 分：若无「按流水重算」，现金就会被这条假值带偏
    )
    conn.commit()
    return conn


def add_buy(
    conn: sqlite3.Connection,
    code: str,
    day: str,
    qty: int,
    price_cents: int,
    fee_cents: int = 30,
) -> None:
    """往流水里写一笔买入。

    功能：
        含费支出 = 成交额 + 手续费（买入税为 0），与 `account/fees.py` 的定义一致。

    参数：
        conn: 内存库连接。
        code: 股票代码。
        day: 成交日。
        qty: 股数。
        price_cents: 成交价（分/股）。
        fee_cents: 手续费（分）。

    返回：无。

    异常：写入失败时抛 `sqlite3.Error`。

    副作用：写 `trade` 一行。
    """
    amount = qty * price_cents
    conn.execute(
        "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
        " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
        " op_type, reason) VALUES ('rightlong', ?, ?, '买入', ?, ?, ?, NULL, ?, 0, ?, '买入', '用例')",
        (code, code, qty, price_cents, amount + fee_cents, fee_cents, day),
    )
    conn.commit()


def add_sell(
    conn: sqlite3.Connection,
    code: str,
    day: str,
    qty: int,
    price_cents: int,
    fee_cents: int = 30,
    tax_cents: int = 500,
) -> None:
    """往流水里写一笔卖出。

    功能：
        净得 = 成交额 − 手续费 − 印花税，与 `account/fees.py` 的定义一致。

    参数：
        conn: 内存库连接。
        code: 股票代码。
        day: 成交日。
        qty: 股数。
        price_cents: 成交价（分/股）。
        fee_cents: 手续费（分）。
        tax_cents: 印花税（分）。

    返回：无。

    异常：写入失败时抛 `sqlite3.Error`。

    副作用：写 `trade` 一行。
    """
    amount = qty * price_cents
    conn.execute(
        "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
        " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
        " op_type, reason) VALUES ('rightlong', ?, ?, '卖出', ?, ?, NULL, ?, ?, ?, ?, '止损', '用例')",
        (
            code,
            code,
            qty,
            price_cents,
            amount - fee_cents - tax_cents,
            fee_cents,
            tax_cents,
            day,
        ),
    )
    conn.commit()


def test_require_tables_raises_when_holding_missing() -> None:
    """缺 `holding` 表必须抛 `GateFailure`，不许带着半套表跑下去。

    功能：
        `trader` 要同时读行情与账户四张表；缺任一张都属「数据在但不对」，
        契约要求退 2 并指名缺哪张。

    参数：无。

    返回：无。

    异常：不抛即断言失败。

    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE bar (kind TEXT, code TEXT, trade_date TEXT)")
    conn.execute("CREATE TABLE account (id TEXT)")
    conn.execute("CREATE TABLE trade (id INTEGER)")
    with pytest.raises(GateFailure) as excinfo:
        trader_run.require_tables(conn, Path("data/test.db"))
    message = str(excinfo.value)
    assert "holding" in message, f"报错应点名缺 holding，实得 {message!r}"
    assert "trade" not in message.split("缺表")[1].split("]")[0], (
        f"trade 表在库内，不该被列为缺失，实得 {message!r}"
    )


def test_load_account_raises_when_absent() -> None:
    """`account` 表没有该账户行时必须抛，不许静默造默认账户。

    功能：
        伪造默认账户会让「没建账」伪装成「零交易」，四等式全部自洽通过，
        所以这里必须 fail-closed 而不是返回 None。

    参数：无。

    返回：无。

    异常：不抛即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    assert trader_run.load_account(conn, "rightlong").cash_cents == 1, (
        "应原样读出库内现金"
    )
    with pytest.raises(GateFailure):
        trader_run.load_account(conn, "leftlong")


def test_table_columns_absent_table_returns_empty() -> None:
    """表不存在时 `table_columns` 返回空集合，不抛异常。

    功能：
        老库（`schema_version=4`）没有 `neckline_cents` / `close_reason` 两列，
        取列名这一步必须能容忍「列不存在」，由调用方决定缺列怎么办。

    参数：无。

    返回：无。

    异常：抛异常即断言失败。

    副作用：仅内存。
    """
    conn = sqlite3.connect(":memory:")
    assert trader_run.table_columns(conn, "no_such_table") == set()
    conn.execute("CREATE TABLE t (a INTEGER, b TEXT)")
    assert trader_run.table_columns(conn, "t") == {"a", "b"}


def test_cash_as_of_replays_flow_not_account_column() -> None:
    """现金必须按流水重算，不能用 `account.cash_cents`。

    功能：
        库里那条账户现金被故意写成 1 分；买入一笔 100 股 × 10.00 元 + 30 分手续费后，
        截至当日现金应为 `20,000,000 − 100,030`。若实现偷懒读账户列，
        结果会是 1 分，本用例立刻失败。

    参数：无。

    返回：无。

    异常：数值不符即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    add_buy(conn, "601398", "2026-12-02", qty=100, price_cents=1000)
    rows = trader_run.load_trade_rows(conn, "rightlong", "2026-12-02")
    cash = trader_run.cash_as_of(rows, PRINCIPAL_CENTS, "2026-12-02")
    assert cash == PRINCIPAL_CENTS - 100_030, f"现金应按流水重算，实得 {cash} 分"


def test_cash_as_of_respects_upto_boundary() -> None:
    """`upto` 之后发生的成交不得计入。

    功能：
        12-03 的买入不能出现在 12-02 的现金里；这是「回放历史日期」的核心边界，
        写漏了会让历史总资产提前包含未来成交。

    参数：无。

    返回：无。

    异常：数值不符即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    add_buy(conn, "601398", "2026-12-02", qty=100, price_cents=1000)
    add_buy(conn, "600519", "2026-12-03", qty=100, price_cents=2000)
    rows = trader_run.load_trade_rows(conn, "rightlong", "2026-12-03")
    cash_two = trader_run.cash_as_of(rows, PRINCIPAL_CENTS, "2026-12-02")
    cash_three = trader_run.cash_as_of(rows, PRINCIPAL_CENTS, "2026-12-03")
    assert cash_two == PRINCIPAL_CENTS - 100_030
    assert cash_three == PRINCIPAL_CENTS - 100_030 - 200_030
    assert cash_three < cash_two, "12-03 多买一笔，现金必须更少"


def test_replay_holdings_adds_and_clears() -> None:
    """流水重放：买入累加、卖出扣减、扣到 0 即出池。

    功能：
        `holding` 表只存当前一份，历史持仓只能靠流水重放得到；
        这里验证「部分卖出后剩多少」与「全部卖出后不在池内」两种情形。

    参数：无。

    返回：无。

    异常：映射不符即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    add_buy(conn, "601398", "2026-12-01", qty=300, price_cents=1000)
    add_buy(conn, "600519", "2026-12-01", qty=100, price_cents=2000)
    add_sell(conn, "601398", "2026-12-02", qty=100, price_cents=1100)
    rows = trader_run.load_trade_rows(conn, "rightlong", "2026-12-02")
    held = trader_run.replay_holdings(rows, "2026-12-02")
    assert held == {"601398": 200, "600519": 100}, f"重放结果应为 200/100，实得 {held}"


def test_replay_holdings_drops_code_sold_out() -> None:
    """全部卖出的代码必须从持仓里消失，不能留 0 股。

    功能：
        留 0 股会让后续 `market_value_cents` 算出 0 市值条目，
        在持仓四段里冒出一个「持有 0 股」的荒诞行。

    参数：无。

    返回：无。

    异常：遗留该代码即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    add_buy(conn, "601398", "2026-12-01", qty=100, price_cents=1000)
    add_sell(conn, "601398", "2026-12-02", qty=100, price_cents=1100)
    rows = trader_run.load_trade_rows(conn, "rightlong", "2026-12-02")
    held = trader_run.replay_holdings(rows, "2026-12-02")
    assert held == {}, f"清仓后应无持仓，实得 {held}"


def test_replay_holdings_does_not_go_negative() -> None:
    """卖出多于持有时按出池处理，不留负数。

    功能：
        流水本身可能有缺口（历史账不完整）；负数持仓会让市值变成负值、
        把总资产压小，比「按 0 出池」更难查。这里钉住「不出负数」。

    参数：无。

    返回：无。

    异常：出现负数即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    add_buy(conn, "601398", "2026-12-01", qty=100, price_cents=1000)
    add_sell(conn, "601398", "2026-12-02", qty=300, price_cents=1100)
    rows = trader_run.load_trade_rows(conn, "rightlong", "2026-12-02")
    held = trader_run.replay_holdings(rows, "2026-12-02")
    assert "601398" not in held, f"卖超后不应留持仓，实得 {held}"


def test_prev_trading_day_picks_real_previous_day() -> None:
    """前一日取日历里真正的上一交易日，不是 `as_of` 减一天。

    功能：
        12-07 是周一，减一天是周日（没有行情）；若实现按日期减一天，
        前一日市值会算成 0，把当日盈亏放大成全部资产。

    参数：无。

    返回：无。

    异常：取到 12-06 即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    assert trader_run.prev_trading_day(conn, "2026-12-07") == "2026-12-04", (
        "12-07 的上一交易日应是 12-04（跳过周末）"
    )


def test_prev_trading_day_ignores_non_daily_kinds() -> None:
    """交易日历只认 `kind='daily'`。

    功能：
        库里有一条 `kind='index'` 的 12-05，若日历不按 kind 过滤，
        12-07 的前一日会被错算成 12-05。

    参数：无。

    返回：无。

    异常：取到 12-05 即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    assert trader_run.prev_trading_day(conn, "2026-12-07") != "2026-12-05", (
        "index 类的行不得进交易日历"
    )


def test_prev_trading_day_returns_none_at_series_start() -> None:
    """没有任何更早行情时返回 None，让调用方按「首日」处理。

    功能：
        返回一个假日期会让首日的当日盈亏凭空出现一笔，故必须给 None。

    参数：无。

    返回：无。

    异常：不是 None 即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    assert trader_run.prev_trading_day(conn, "2026-11-30") is None


def test_load_holdings_filters_by_buy_date() -> None:
    """持仓必须按 `buy_date <= as_of` 过滤，不许把未来买入算进历史。

    功能：
        `holding` 表只存当前状态；回放 12-02 时，12-03 才买入的那只必须被排除。

    参数：无。

    返回：无。

    异常：混入未来持仓即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    conn.execute(
        "INSERT INTO holding (account_id, code, name, qty, cost_total_cents,"
        " cost_px_cents, stop_price_cents, buy_date)"
        " VALUES ('rightlong', '601398', '工商银行', 100, 100030, 1000, 950, '2026-12-01')"
    )
    conn.execute(
        "INSERT INTO holding (account_id, code, name, qty, cost_total_cents,"
        " cost_px_cents, stop_price_cents, buy_date)"
        " VALUES ('rightlong', '600519', '贵州茅台', 100, 200030, 2000, 1900, '2026-12-03')"
    )
    conn.commit()
    holdings = trader_run.load_holdings(conn, "rightlong", "2026-12-02")
    codes = [item.code for item in holdings]
    assert codes == ["601398"], f"12-02 只该有 601398，实得 {codes}"


def test_load_holdings_tolerates_missing_neckline_column() -> None:
    """老库缺 `neckline_cents` 时按 0 处理，不炸也不编造线价。

    功能：
        `data/w34_full.db` 停在 `schema_version=4`，没有 005 迁移加的颈线列；
        缺列必须能读出持仓并把颈线记为 0（0 = 该线不设）。

    参数：无。

    返回：无。

    异常：抛异常或颈线非 0 即断言失败。

    副作用：仅内存。
    """
    conn = build_conn()
    conn.execute(
        "INSERT INTO holding (account_id, code, name, qty, cost_total_cents,"
        " cost_px_cents, stop_price_cents, buy_date)"
        " VALUES ('rightlong', '601398', '工商银行', 100, 100030, 1000, 950, '2026-12-01')"
    )
    conn.commit()
    holdings = trader_run.load_holdings(conn, "rightlong", "2026-12-02")
    assert len(holdings) == 1
    assert holdings[0].neckline_cents == 0, "缺列时颈线必须记 0，不许编造线价"
