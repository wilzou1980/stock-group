"""丙·禁买期：止损后 5 个交易日内禁止再买同一只。

功能：守住 trader-contracts.md §2.4 与 data-model.md「op_type 三值不对称」。
      只有 op_type='止损' 触发禁买期，止盈不触发；离场日计第 1 日，第 6 日可买。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：每个用例用 SQLite 内存库，不落盘、不污染 data/stockgroup.db。

⚠️ 契约冲突（已于 2026-12-05 由架构师 ef5ee17 订正，现为一致状态）：
  trader-contracts.md:126-130 原有两条互相矛盾的内容：
    规则：「交易日数 ≤ 5 禁买，离场日计第 1 日，第 6 日可买」；
    旧例子：「止损日 12-01 → 12-02/03/04/05/08 禁买，12-09 可买」。
  旧例子把休市的 12-05（周六）当成交易日、又漏掉了 12-07（周一），与规则不符。
  ef5ee17 已把例子订正为「12-01/02/03/04/07 禁买，12-08 可买」，与规则一致；
  本文件以规则为准，并由 test_contract_example_matches_trading_day_rule 正向钉死
  「例子集合 == 规则推出的禁买日集合」。
  日历依据（D:\\deepseek runtime 3.12.14 复核）：12-01 周二、12-02 周三、12-03 周四、
  12-04 周五、12-05 **周六休市**、12-06 周日、12-07 周一、12-08 周二、12-09 周三。
  按规则数交易日：D1=12-01、D2=12-02、D3=12-03、D4=12-04、D5=12-07、D6=12-08 解禁。

⚠️ 数据绑定：trader-contracts.md §2.4.1（ef5ee17 新增，`:137-170`）已钉死
   「连接取 `self.conn` 实例属性、签名不加 `conn` 形参、未绑定则抛 AttributeError」，
   交易日历取 `bar` 表 `kind='daily'` 的 `DISTINCT trade_date`。
   本用例仍保留两种绑定方式的探测（见 `_make_trader`），以便实现对旧写法尚有残留时
   报出可读的失败原因，而不是静默跳过。返回值须为 bool 字面量（契约 `:170` 引本文件
   `:225-226` 的 `isinstance(result, bool)`）。
"""

from __future__ import annotations

import inspect
import sqlite3
from collections.abc import Iterator
from datetime import date

import pytest
from stockgroup.traders.base import TraderBase

# 止损日 2026-12-01，按「交易日数」规则逐日期望：True = 禁买，False = 可买
BAN_CASES: tuple[tuple[str, bool], ...] = (
    ("2026-12-01", True),   # 离场当日即 D1，禁买（契约：离场日计第 1 日）
    ("2026-12-02", True),   # D2
    ("2026-12-03", True),   # D3
    ("2026-12-04", True),   # D4
    ("2026-12-07", True),   # D5（周一，前一日 12-05/12-06 休市）
    ("2026-12-08", False),  # D6，解禁
    ("2026-12-09", False),
    ("2026-12-10", False),
)

# 契约例子里的禁买日（trader-contracts.md:132，ef5ee17 订正后）——必须与上面的规则一致
CONTRACT_EXAMPLE_BANNED: frozenset[str] = frozenset(
    {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"}
)

# 建最小表集：只建 check_ban_period 依赖的 account / trade 表，另加 bar 表充当交易日历
SCHEMA_SQL = """
CREATE TABLE account (
    id       TEXT PRIMARY KEY,
    display  TEXT NOT NULL
);
CREATE TABLE trade (
    id               INTEGER PRIMARY KEY,
    account_id       TEXT    NOT NULL,
    code             TEXT    NOT NULL,
    name             TEXT    NOT NULL,
    side             TEXT    NOT NULL,
    qty              INTEGER NOT NULL,
    price_raw_cents  INTEGER NOT NULL,
    cost_total_cents INTEGER NOT NULL,
    net_proceeds_cents INTEGER NOT NULL,
    fee_cents        INTEGER NOT NULL,
    tax_cents        INTEGER NOT NULL,
    trade_date       TEXT    NOT NULL,
    op_type          TEXT    NOT NULL,
    reason           TEXT,
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    CONSTRAINT ck_trade_side CHECK (side IN ('买入', '卖出')),
    CONSTRAINT ck_trade_op_type CHECK (op_type IN ('买入', '止盈', '止损')),
    CONSTRAINT fk_trade_account FOREIGN KEY (account_id) REFERENCES account(id)
);
CREATE TABLE bar (
    id          INTEGER PRIMARY KEY,
    kind        TEXT    NOT NULL,
    code        TEXT    NOT NULL,
    trade_date  TEXT    NOT NULL,
    close_cents INTEGER NOT NULL
);
"""

INSERT_SQL = (
    "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents, cost_total_cents,"
    " net_proceeds_cents, fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at)"
    " VALUES ('rightlong', '600036', '招商银行', '卖出', 100, 4300, 0, 425000, 129, 215,"
    " '2026-12-01', ?, '测试用离场记录', '2026-12-01 15:00:00', '2026-12-01 15:00:00')"
)

# 2026-11-30 ~ 2026-12-11 之间的真实交易日（周末剔除）
TRADING_DAYS_2026_12: tuple[str, ...] = (
    "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
    "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11",
)


class _ProbeTrader(TraderBase):
    """最小可实例化的被测实现，只用于调用基类方法。

    功能：实现抽象方法 scan_candidates，使基类的具体方法可被调用。
    """

    trader_id = "probe"
    display_name = "探针"

    def scan_candidates(self, as_of: date, data: object) -> list[object]:
        """返回空候选：本探针不选股。

        功能：满足抽象方法要求。
        参数：
            as_of: 交易日。
            data: 数据端口（未使用）。
        返回：
            空列表。
        异常：无。
        副作用：无。
        """
        return []


def _build_db(op_type: str) -> sqlite3.Connection:
    """建一个只含 account/trade/bar 的内存库，写入一笔指定类型的离场记录。

    功能：为禁买期用例准备数据；bar 表提供交易日历，供实现按交易日计数。
    参数：
        op_type: 离场类型，'止损' 或 '止盈'。
    返回：
        连接对象，已开启外键约束并提交。
    异常：建表失败时抛 sqlite3.Error。
    副作用：仅内存，不写磁盘。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert enabled == 1, "PRAGMA foreign_keys=ON 未生效，规范 3.1 要求每连接必须开启"
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO account (id, display) VALUES ('rightlong', '右侧长期持有交易员')")
    conn.execute(INSERT_SQL, (op_type,))
    conn.executemany(
        "INSERT INTO bar (kind, code, trade_date, close_cents) VALUES ('daily', '600036', ?, ?)",
        [(day, 4_300) for day in TRADING_DAYS_2026_12],
    )
    conn.commit()
    return conn


@pytest.fixture()
def stop_db() -> Iterator[sqlite3.Connection]:
    """带一条 12-01 止损记录的内存库。

    功能：禁买期主用例的数据前置。
    参数：无。
    返回：
        已提交的连接，用例结束自动关闭。
    异常：建库失败时抛出。
    副作用：仅内存。
    """
    conn = _build_db("止损")
    try:
        yield conn
    finally:
        conn.close()


def _make_trader(conn: sqlite3.Connection) -> TraderBase:
    """构造被测交易员实例并尝试绑定数据库。

    功能：优先用显式 conn 形参，其次用实例属性 conn；两者都不支持时报契约缺口。
    参数：
        conn: 已准备好的 sqlite3 连接。
    返回：
        交易员实例。
    异常：
        AssertionError: 契约未说明数据绑定方式且实现两种都不支持时抛出。
    副作用：可能给实例挂一个 conn 属性。
    """
    params = inspect.signature(TraderBase.check_ban_period).parameters
    accepts_conn = "conn" in params
    try:
        trader = _ProbeTrader()
    except TypeError as exc:
        pytest.fail(f"无法构造 TraderBase 子类实例：{exc}")
    if not accepts_conn:
        try:
            trader.conn = conn  # type: ignore[attr-defined]
        except (AttributeError, TypeError) as exc:
            pytest.fail(
                "契约缺口：check_ban_period 签名无 conn 形参，实例也无法挂 conn 属性"
                f"（{exc}）。需架构层补充数据绑定方式。"
            )
    return trader


def _check_ban(trader: TraderBase, code: str, as_of: str, conn: sqlite3.Connection) -> bool:
    """按实现支持的签名调用禁买判定。

    功能：签名带 conn 时显式传入，否则依赖实例绑定。
    参数：
        trader: 被测实例。
        code: 股票代码。
        as_of: 交易日字符串。
        conn: 数据库连接。
    返回：
        True 表示禁买。
    异常：
        ValueError: 返回值不是 bool 时抛出。
    副作用：无。
    """
    params = inspect.signature(TraderBase.check_ban_period).parameters
    day = date.fromisoformat(as_of)
    if "conn" in params:
        result = TraderBase.check_ban_period(trader, code, day, conn=conn)
    else:
        result = TraderBase.check_ban_period(trader, code, day)
    if not isinstance(result, bool):
        raise TypeError(f"check_ban_period 必须返回 bool，收到 {type(result).__name__}")
    return result


def test_contract_example_matches_trading_day_rule() -> None:
    """契约例子与契约规则必须一致，本测试把「两者相等」正向钉死。

    功能：契约例子（trader-contracts.md:132，ef5ee17 订正后）为「止损日 2026-12-01，
          则 12-01/02/03/04/07 禁买，12-08 可买」；按「交易日数」规则数出 D1=12-01、
          D2=12-02、D3=12-03、D4=12-04、D5=12-07、D6=12-08 解禁。
          这条用例断言例子集合恰好等于规则推出的禁买日集合，任一侧被改动即失败。
    参数：无。
    返回：无。
    异常：两侧集合不等即断言失败，说明契约例子与规则再次出现偏差。
    副作用：无。
    """
    rule_banned = {day for day, banned in BAN_CASES if banned}
    assert set(CONTRACT_EXAMPLE_BANNED) == rule_banned, (
        "契约例子与交易日规则不一致："
        f"例子多出 {sorted(set(CONTRACT_EXAMPLE_BANNED) - rule_banned)}，"
        f"规则多出 {sorted(rule_banned - set(CONTRACT_EXAMPLE_BANNED))}"
    )
    assert "2026-12-05" not in rule_banned, "2026-12-05 是周六休市，不应出现在禁买日集合中"
    assert "2026-12-07" in rule_banned, "按交易日规则 12-07（周一、D5）应在禁买期内"


@pytest.mark.parametrize(("as_of", "expected_banned"), BAN_CASES)
def test_ban_period_after_stop_loss(
    stop_db: sqlite3.Connection, as_of: str, expected_banned: bool
) -> None:
    """止损后 5 个交易日内禁买，第 6 个交易日起可买。

    功能：逐日校验禁买判定，覆盖离场当日、第 5 日与解禁日三个边界。
    参数：
        stop_db: 带一条 12-01 止损记录的内存库。
        as_of: 待判定的交易日。
        expected_banned: 期望是否禁买。
    返回：无。
    异常：判定结果与期望不符即断言失败。
    副作用：无（只读查询）。
    """
    trader = _make_trader(stop_db)
    actual = _check_ban(trader, "600036", as_of, stop_db)
    assert actual is expected_banned, (
        f"止损日 2026-12-01，{as_of} 禁买判定应为 {expected_banned}，实得 {actual}"
    )


def test_ban_period_ignores_take_profit() -> None:
    """止盈不进入禁买期。

    功能：data-model.md 强调 op_type 三值不对称，止盈禁止混进禁买判定。
    参数：无。
    返回：无。
    异常：止盈被当成禁买触发条件时断言失败。
    副作用：建一个内存库。
    """
    conn = _build_db("止盈")
    try:
        trader = _make_trader(conn)
        for as_of in ("2026-12-02", "2026-12-03", "2026-12-04"):
            assert _check_ban(trader, "600036", as_of, conn) is False, (
                f"{as_of} 上一次是止盈，不应禁买"
            )
    finally:
        conn.close()


def test_ban_period_only_affects_the_stopped_code(stop_db: sqlite3.Connection) -> None:
    """禁买期只对止损的那只票生效，不牵连其它代码。

    功能：防止实现把禁买做成账户级或全市场级。
    参数：
        stop_db: 带一条 600036 止损记录的内存库。
    返回：无。
    异常：其它代码被判禁买时断言失败。
    副作用：无。
    """
    trader = _make_trader(stop_db)
    assert _check_ban(trader, "600036", "2026-12-02", stop_db) is True, "600036 在禁买期内"
    assert _check_ban(trader, "000001", "2026-12-02", stop_db) is False, (
        "000001 未止损，不应被 600036 的禁买期牵连"
    )


def test_ban_period_expires_after_window(stop_db: sqlite3.Connection) -> None:
    """久远之前的止损不再产生禁买。

    功能：防止实现把「最近一次止损」判成「任意一次止损」。
    参数：
        stop_db: 带一条 12-01 止损记录的内存库。
    返回：无。
    异常：一个月后仍禁买即断言失败。
    副作用：无。
    """
    trader = _make_trader(stop_db)
    assert _check_ban(trader, "600036", "2027-01-15", stop_db) is False, (
        "2027-01-15 距 12-01 已远超 5 个交易日，不应禁买"
    )
