"""连续跌破计数日终刷新的契约用例（D-16 / D-17 / D-18，`daily-write-gaps-contracts.md` §四）。

功能：
    守住 `account/ratchet_refresh.py::refresh_stopcount` 的三条硬约束——
    D-16 连续跌破累加、站回线上归零；
    D-17 三线各自计数不串（止损价 / 颈线 / 吊灯独立）；
    D-18 与判定侧 `_pending_stop_line` 同日同结果（表 below_days=3 时
        `apply_stops` 返 `deferred=True, price_cents=None` 的「甲-止损价」决策）。
    另覆盖裁定 Q-7：停牌日不推进 `last_date`。

    金额一律整数分，时间 UTC TEXT。内存库，不碰真库。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：仅进程内内存 SQLite。
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from stockgroup.account.models import Holding
from stockgroup.account.ratchet_refresh import refresh_stopcount
from stockgroup.traders.base import TraderBase

# 内存库最小结构：stopcount（data-model.md §2.5）+ ratchet（吊灯线来源）
SCHEMA: str = """
CREATE TABLE account (id TEXT PRIMARY KEY);
INSERT INTO account (id) VALUES ('rightlong');
CREATE TABLE ratchet (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL, account_id TEXT NOT NULL,
    peak_close_cents INTEGER NOT NULL, peak_date TEXT NOT NULL,
    chandelier_cents INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE stopcount (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL, account_id TEXT NOT NULL,
    line_type TEXT NOT NULL, below_days INTEGER NOT NULL, last_date TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CONSTRAINT ck_stopcount_line_type CHECK (line_type IN ('止损价','颈线','吊灯')),
    CONSTRAINT ck_stopcount_below CHECK (below_days >= 0)
);
CREATE UNIQUE INDEX uk_stopcount ON stopcount(code, account_id, line_type);
"""


def _open_db() -> sqlite3.Connection:
    """建内存库、建表、校验 foreign_keys 已开。

    功能：每个用例一个全新连接即一个干净库。
    参数：无。
    返回：已开启 foreign_keys 的内存连接。
    异常：AssertionError（foreign_keys 未生效）。
    副作用：仅进程内内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _seed_stopcount(
    conn: sqlite3.Connection, code: str, lines: tuple[str, ...]
) -> None:
    """给某票 seed 若干条线的计数行（初值 below_days=0、last_date=12-04）。

    功能：给用例准备已知起点，只有 seed 过的线才参与刷新（行缺失跳过不新建）。
    参数：
        conn: 数据库连接。
        code: 代码。
        lines: 要 seed 的线名元组。
    返回：无。
    异常：无。
    副作用：INSERT 若干行并提交。
    """
    for line_type in lines:
        conn.execute(
            "INSERT INTO stopcount (code, account_id, line_type, below_days, last_date,"
            " created_at, updated_at) VALUES (?, ?, ?, 0, '2026-12-04', ?, ?)",
            (
                code,
                "rightlong",
                line_type,
                "2026-12-04 00:00:00",
                "2026-12-04 00:00:00",
            ),
        )
    conn.commit()


def _seed_ratchet(conn: sqlite3.Connection, code: str, chandelier_cents: int) -> None:
    """给某票 seed 棘轮行（供吊灯线取值）。

    功能：`rules.chandelier_line_cents` 只在 ratchet 表有行且吊灯线 > 含费成本时才 live。
    参数：
        conn: 数据库连接。
        code: 代码。
        chandelier_cents: 吊灯线（分）。
    返回：无。
    异常：无。
    副作用：INSERT 一行并提交。
    """
    conn.execute(
        "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
        " chandelier_cents, created_at, updated_at) VALUES (?, ?, 0, '2026-12-01', ?, ?, ?)",
        (
            code,
            "rightlong",
            chandelier_cents,
            "2026-12-01 00:00:00",
            "2026-12-01 00:00:00",
        ),
    )
    conn.commit()


def _below(conn: sqlite3.Connection, code: str, line_type: str) -> tuple[int, str]:
    """读某票某线的 (below_days, last_date)。

    功能：供断言比对。
    参数：
        conn: 数据库连接。
        code: 代码。
        line_type: 线名。
    返回：(below_days, last_date)。
    异常：断言失败（行不存在）。
    副作用：无。
    """
    row = conn.execute(
        "SELECT below_days, last_date FROM stopcount"
        " WHERE code = ? AND account_id = ? AND line_type = ?",
        (code, "rightlong", line_type),
    ).fetchone()
    assert row is not None, f"stopcount 行不存在：{code}/{line_type}"
    return int(row[0]), str(row[1])


def _holding(
    code: str,
    cost_px_cents: int,
    stop_price_cents: int,
    neckline_cents: int = 0,
    buy_date: str = "2026-11-01",
) -> Holding:
    """构造持仓，显式给出三线相关字段。

    功能：三线的来源分别是 stop_price / neckline / ratchet 吊灯线，用例要逐项控制。
    参数：
        code: 代码。
        cost_px_cents: 含费成本价（分）。
        stop_price_cents: 止损价（分）。
        neckline_cents: 颈线（分），0 表示不设。
        buy_date: 买入日。
    返回：Holding 实例。
    异常：无。
    副作用：无。
    """
    return Holding(
        account_id="rightlong",
        code=code,
        name="测试股",
        qty=1000,
        cost_total_cents=cost_px_cents * 1000,
        cost_px_cents=cost_px_cents,
        stop_price_cents=stop_price_cents,
        neckline_cents=neckline_cents,
        buy_date=buy_date,
    )


class DayPort:
    """按交易日索引收盘价的假行情端口。

    功能：`refresh_stopcount` 只调 `bars(code, as_of, 1)`，末根 trade_date 必须等于
        as_of 才算有行情；本端口按 as_of 给出当日唯一一根，停牌日直接不给。
    参数：
        close_by_day: 交易日到收盘价（分）的映射；没有的键视为停牌。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, close_by_day: dict[str, int]) -> None:
        self._close_by_day = close_by_day

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回当日唯一一根日 K；停牌返回空列表。

        功能：给 `_today_close_cents` 判定当日行情。
        参数：
            code: 代码（未用）。
            as_of: 交易日。
            count: 根数（未用）。
        返回：日 K 列表（0 或 1 根）。
        异常：无。
        副作用：无。
        """
        del code, count
        if as_of not in self._close_by_day:
            return []
        close = self._close_by_day[as_of]
        return [
            {
                "trade_date": as_of,
                "open_cents": close,
                "high_cents": close + 10,
                "low_cents": close - 10,
                "close_cents": close,
            }
        ]


class StopsData:
    """给 `apply_stops` 用的只读数据端口（pool 空、 bars 给连续 3 根）。

    功能：`apply_stops` 第 0 步调 `data.pool()` 做 ST 强制清仓判定，这里返回空池
        让该步为空转；`bars()` 返回连续 3 根收盘低于止损价的日 K，最低价高于
        5% 线，避免乙先触发，确保命中「甲-止损价」。
    参数：
        bars: 连续 3 根日 K（升序）。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, bars: list[dict[str, Any]]) -> None:
        self._bars = bars

    def pool(self, as_of_text: str) -> list[dict[str, Any]]:
        """返回空池（无 ST / 退市整理标的）。

        功能：让强制清仓判定空转。
        参数：
            as_of_text: 交易日（未用）。
        返回：空列表。
        异常：无。
        副作用：无。
        """
        del as_of_text
        return []

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回连续日 K（升序，末根为当日）。

        功能：给 `_pending_stop_line` 数连续跌破根数。
        参数：
            code: 代码（未用）。
            as_of: 交易日（未用）。
            count: 根数（未用，固定返回构造的 3 根）。
        返回：日 K 列表。
        异常：无。
        副作用：无。
        """
        del code, as_of, count
        return self._bars

    def industry(self, code: str, as_of: str) -> str | None:
        """假实现：不提供行业归属。

        功能：满足 `DataPort` 协议（同板块判据按「无行业」处理）。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        del code, as_of
        return None

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：`apply_stops` 不消费快照。"""
        del code, as_of
        return None

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：`apply_stops` 不消费财务指标。"""
        del code, as_of
        return None

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：`apply_stops` 不消费资金流。"""
        del code, as_of
        return None

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：`apply_stops` 不消费估值。"""
        del code, as_of
        return None

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """假实现：`apply_stops` 不消费 52 周高低。"""
        del code, as_of
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """假实现：`apply_stops` 不消费历史收盘。"""
        del code, day
        return None


class ProbeTrader(TraderBase):
    """可实例化探针，只调基类 `apply_stops`。

    功能：实现抽象方法 `scan_candidates`（本用例不测选股）。
    参数：无。
    返回：无。
    异常：无。
    副作用：无。
    """

    trader_id = "rightlong"
    display_name = "探针"

    def scan_candidates(self, as_of: date, data: Any) -> list[Any]:
        """返回空候选。

        功能：满足抽象方法契约。
        参数：
            as_of: 交易日（未用）。
            data: 数据端口（未用）。
        返回：空列表。
        异常：无。
        副作用：无。
        """
        del as_of, data
        return []


def test_below_days_accumulate_then_reset() -> None:
    """D-16：三线各自累加、站回线上归零。

    功能：止损价 1000 / 颈线 1100 / 吊灯 1200（ratchet seed，成本 500），
        close=900 全破 → 三行 below_days=1、last_date=当日；
        close=1200 全站回 → 三行 below_days=0。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    code = "600001"
    _seed_stopcount(conn, code, ("止损价", "颈线", "吊灯"))
    _seed_ratchet(conn, code, 1200)
    h = _holding(code, cost_px_cents=500, stop_price_cents=1000, neckline_cents=1100)

    r1 = refresh_stopcount(
        conn,
        "rightlong",
        [h],
        DayPort({"2026-12-11": 900}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert len(r1) == 3
    for line in ("止损价", "颈线", "吊灯"):
        assert _below(conn, code, line) == (1, "2026-12-11")

    r2 = refresh_stopcount(
        conn,
        "rightlong",
        [h],
        DayPort({"2026-12-12": 1200}),
        "2026-12-12",
        "2026-12-12 12:00:00",
    )
    assert len(r2) == 3
    for line in ("止损价", "颈线", "吊灯"):
        assert _below(conn, code, line) == (0, "2026-12-12")
    assert all(item["new_below_days"] == 0 for item in r2 if "new_below_days" in item)


def test_three_lines_count_independently() -> None:
    """D-17：三线各自计数不串（注：契约表格线值写反，按 `close<limit` 正解）。

    功能：止损价 1100、颈线 1000，close=1050 → 只有止损价被破：
        止损价行 below_days=1、颈线行 below_days=0。若实现把三线合并成
        「有效防线一个计数」，两行会同时变，即红。吊灯线不设（ratchet 无行）。
        契约 D-17 表格写「止损价 1000 / 颈线 1100 → 止损价 1 颈线 0」，
        按 §4.2 规则 3 正确结果应是止损价 0 颈线 1，故选对调的线值来验证
        其括号里的核心意图「三线各自计数不串」；此笔误已在回执申报。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    code = "600002"
    _seed_stopcount(conn, code, ("止损价", "颈线"))
    h = _holding(code, cost_px_cents=900, stop_price_cents=1100, neckline_cents=1000)

    receipts = refresh_stopcount(
        conn,
        "rightlong",
        [h],
        DayPort({"2026-12-11": 1050}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert len(receipts) == 2
    assert {item["line_type"] for item in receipts} == {"止损价", "颈线"}
    assert _below(conn, code, "止损价") == (1, "2026-12-11")
    assert _below(conn, code, "颈线") == (0, "2026-12-11")
    # 吊灯线不设（ratchet 无行 → chandelier_line_cents=0）→ 走「该线不设」分支，
    # 不判定、不出回执、不新建行（missing 回执只在「线值>0 但 stopcount 无行」时出现）
    assert (
        conn.execute(
            "SELECT count(*) FROM stopcount WHERE code = ? AND line_type = '吊灯'",
            (code,),
        ).fetchone()[0]
        == 0
    )


def test_three_days_matches_pending_stop_line() -> None:
    """D-18：表 below_days=3 时 `apply_stops` 返甲类「甲-止损价」决策。

    功能：连续 3 日 close=980 < 止损价 1000，且 low=960 高于 5% 线 950（乙不触发），
        跑 3 次刷新 → 表 below_days=3；`apply_stops` 用同 3 根 bars 判定 →
        返 1 条 `source="甲-止损价"`、`deferred=True`、`price_cents=None`、
        `op_type=止损` 的决策，与判定侧 `_pending_stop_line` 同日同结果。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    code = "600003"
    _seed_stopcount(conn, code, ("止损价",))
    h = _holding(code, cost_px_cents=1000, stop_price_cents=1000)

    # 3 根连续跌破 K 线：low=960 > 5% 线 950（乙不触发），close=980 < 1000
    bars: list[dict[str, Any]] = [
        {
            "trade_date": day,
            "open_cents": 1000,
            "high_cents": 1100,
            "low_cents": 960,
            "close_cents": 980,
        }
        for day in ("2026-12-09", "2026-12-10", "2026-12-11")
    ]
    for day in ("2026-12-09", "2026-12-10", "2026-12-11"):
        refresh_stopcount(
            conn,
            "rightlong",
            [h],
            DayPort({day: 980}),
            day,
            f"{day} 12:00:00",
        )
    assert _below(conn, code, "止损价") == (3, "2026-12-11")

    decisions = ProbeTrader().apply_stops([h], date(2026, 12, 11), StopsData(bars))
    assert len(decisions) == 1
    decision = decisions[0]
    assert decision.code == code
    assert decision.source == "甲-止损价"
    assert decision.deferred is True
    assert decision.price_cents is None


def test_suspended_day_does_not_advance_last_date() -> None:
    """裁定 Q-7：停牌日（无当日 K 线）跳过，不推进 last_date、不改 below_days。

    功能：stopcount 行初值 below_days=2、last_date=12-04，止损价=1000；
        as_of=12-11 无 K 线（停牌）→ 刷新后仍 (2, '2026-12-04')。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    code = "600004"
    _seed_stopcount(conn, code, ("止损价",))
    conn.execute(
        "UPDATE stopcount SET below_days = 2 WHERE code = ? AND line_type = '止损价'",
        (code,),
    )
    conn.commit()
    h = _holding(code, cost_px_cents=1000, stop_price_cents=1000)

    receipts = refresh_stopcount(
        conn,
        "rightlong",
        [h],
        DayPort({}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert receipts == []
    assert _below(conn, code, "止损价") == (2, "2026-12-04")
