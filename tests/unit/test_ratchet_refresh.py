"""棘轮峰值日终刷新的契约用例（D-12 / D-14 / D-15，`daily-write-gaps-contracts.md` §三）。

功能：
    守住 `account/ratchet_refresh.py::refresh_ratchet` 的三条硬约束——
    D-12 创新高才写（峰值/峰值日/吊灯线一起更新，未创新高四列含 updated_at 全不动）；
    D-14 停牌（末根 trade_date ≠ as_of）跳过、不写、不抛；
    D-15 只上不下、重复跑幂等（峰值不会被下移，已刷过的行 updated_at 不再变）。

    金额一律整数分，时间 UTC TEXT。用内存库，不碰真库。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：仅进程内内存 SQLite。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from stockgroup.account.ratchet_refresh import refresh_ratchet
from tests.unit._trader_helpers import holding

# 棘轮表最小结构（字段名与 data-model.md §2.4 一致）
RATCHET_SCHEMA: str = """
CREATE TABLE ratchet (
    id                INTEGER PRIMARY KEY,
    code              TEXT    NOT NULL,
    account_id        TEXT    NOT NULL,
    peak_close_cents  INTEGER NOT NULL,
    peak_date         TEXT    NOT NULL,
    chandelier_cents  INTEGER NOT NULL,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);
CREATE UNIQUE INDEX uk_ratchet_code_account_id ON ratchet (code, account_id);
"""


def _open_db() -> sqlite3.Connection:
    """建内存库、建棘轮表、校验 foreign_keys 已开。

    功能：每个用例一个全新连接即一个干净库。
    参数：无。
    返回：已开启 foreign_keys 的内存连接。
    异常：AssertionError（foreign_keys 未生效）。
    副作用：仅进程内内存。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.executescript(RATCHET_SCHEMA)
    conn.commit()
    return conn


def _seed_ratchet(
    conn: sqlite3.Connection,
    code: str,
    peak_cents: int,
    peak_date: str = "2026-12-01",
    chandelier_cents: int | None = None,
) -> None:
    """写入一行初始棘轮记录。

    功能：给用例准备已知起点（默认 updated_at 固定，便于断言「未刷新则不变」）。
    参数：
        conn: 数据库连接。
        code: 代码。
        peak_cents: 初始峰值（分）。
        peak_date: 初始峰值日。
        chandelier_cents: 初始吊灯线（分），缺省取 peak−200。
    返回：无。
    异常：无。
    副作用：插入一行并提交。
    """
    chand = peak_cents - 200 if chandelier_cents is None else chandelier_cents
    conn.execute(
        "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
        " chandelier_cents, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            code,
            "rightlong",
            peak_cents,
            peak_date,
            chand,
            "2026-12-01 00:00:00",
            "2026-12-01 00:00:00",
        ),
    )
    conn.commit()


def _row(conn: sqlite3.Connection, code: str) -> tuple[Any, ...]:
    """读出棘轮一行的四列业务值 + updated_at。

    功能：供断言比对。
    参数：
        conn: 数据库连接。
        code: 代码。
    返回：
        (peak_close_cents, peak_date, chandelier_cents, updated_at)。
    异常：断言失败（记录不存在）。
    副作用：无。
    """
    row = conn.execute(
        "SELECT peak_close_cents, peak_date, chandelier_cents, updated_at"
        " FROM ratchet WHERE code = ? AND account_id = ?",
        (code, "rightlong"),
    ).fetchone()
    assert row is not None, f"棘轮记录不存在：{code}"
    return row


class FakePort:
    """假行情端口：bars 返回用例构造好的日 K（含 trade_date）。

    功能：只需 bars 一个方法；`_today_close_cents` 与 `_atr14` 都只消费 bars。
    参数：
        bars_by_code: 代码到日 K 列表的映射（升序，末根为当日）。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, bars_by_code: dict[str, list[dict[str, Any]]]) -> None:
        self._bars = bars_by_code

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回该代码最近 count 根日 K（升序）。

        功能：按 DataPort.bars 语义返回尾部序列。
        参数：
            code: 代码。
            as_of: 截止日（假实现忽略，直接取尾部）。
            count: 根数。
        返回：日 K 列表。
        异常：无。
        副作用：无。
        """
        rows = self._bars.get(code, [])
        return rows[-count:] if count > 0 else rows[:]


def _b(day: str, high: int, low: int, close: int) -> dict[str, Any]:
    """构造一根带 trade_date 的日 K。

    功能：给 `_today_close_cents` 的日期比对与 `_atr14` 的 TR 计算提供字段。
    参数：
        day: 交易日 'YYYY-MM-DD'。
        high: 最高价（分）。
        low: 最低价（分）。
        close: 收盘价（分）。
    返回：日 K 字典。
    异常：无。
    副作用：无。
    """
    return {
        "trade_date": day,
        "open_cents": close,
        "high_cents": high,
        "low_cents": low,
        "close_cents": close,
    }


def _rising_bars(code: str, as_of: str, last_close: int) -> list[dict[str, Any]]:
    """构造 15 根日 K：前 14 根收 1090、高 1100、低 1080，末根收 last_close。

    功能：让 ATR14 可手算——14 个 TR 为 [20]*13 + [50]，种子均线
        (13×20+50)/14 = 310/14 ≈ 22.14 → ROUND_HALF_UP 整数分 = 22，
        无 Wilder 递推（15 根恰得 14 个 TR）。吊灯线 = last_close − 3×22。
    参数：
        code: 代码（仅供调用方组织映射，本函数不写）。
        as_of: 末根交易日。
        last_close: 末根收盘价（分）。
    返回：15 根日 K 列表。
    异常：无。
    副作用：无。
    """
    del code
    bars = [_b("2026-12-0" + str(i + 1), 1100, 1080, 1090) for i in range(14)]
    bars.append(_b(as_of, last_close + 30, 1080, last_close))
    return bars


def test_new_high_updates_peak_and_chandelier() -> None:
    """D-12：创新高时峰值/峰值日/吊灯线一起更新，回执四值正确。

    功能：初始 peak=1000，末根 close=1100 → peak=1100、peak_date=as_of、
        chandelier=1100−3×22=1034；回执 old=1000、new=1100、chandelier=1034。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    _seed_ratchet(conn, "600001", 1000)
    bars = _rising_bars("600001", "2026-12-11", 1100)
    receipts = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600001", cost_px_cents=1000)],
        FakePort({"600001": bars}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["code"] == "600001"
    assert receipt["old_peak_cents"] == 1000
    assert receipt["new_peak_cents"] == 1100
    assert receipt["chandelier_cents"] == 1034
    assert receipt["peak_date"] == "2026-12-11"
    peak, peak_date, chand, updated = _row(conn, "600001")
    assert (peak, peak_date, chand, updated) == (
        1100,
        "2026-12-11",
        1034,
        "2026-12-11 12:00:00",
    )


def test_no_new_high_keeps_all_four_columns() -> None:
    """D-12：未创新高时四列（含 updated_at）全不动。

    功能：初始 peak=1000，末根 close=900 → is_new_peak 假 → 不写任何列，
        连 updated_at 都不推进；回执为空。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    _seed_ratchet(conn, "600002", 1000)
    bars = _rising_bars("600002", "2026-12-11", 900)
    receipts = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600002", cost_px_cents=1000)],
        FakePort({"600002": bars}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert receipts == []
    assert _row(conn, "600002") == (1000, "2026-12-01", 800, "2026-12-01 00:00:00")


def test_suspended_holding_skipped() -> None:
    """D-14：停牌（末根 trade_date ≠ as_of）跳过、不写、不抛。

    功能：末根日期 2026-12-10 ≠ as_of 2026-12-11 → `_today_close_cents` 返 None
        → 不读 ratchet 行也不写；回执为空，四列不变。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    _seed_ratchet(conn, "600003", 1000)
    bars = _rising_bars("600003", "2026-12-10", 1100)
    receipts = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600003", cost_px_cents=1000)],
        FakePort({"600003": bars}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert receipts == []
    assert _row(conn, "600003") == (1000, "2026-12-01", 800, "2026-12-01 00:00:00")


def test_missing_ratchet_row_skipped_no_create() -> None:
    """ratchet 行缺失跳过、不新建（裁定 Q-5）。

    功能：有当日收盘但 ratchet 无行 → 不抛、不 INSERT、回执为空。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    bars = _rising_bars("600004", "2026-12-11", 1100)
    receipts = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600004", cost_px_cents=1000)],
        FakePort({"600004": bars}),
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert receipts == []
    assert conn.execute("SELECT count(*) FROM ratchet").fetchone()[0] == 0


def test_only_up_never_down_idempotent() -> None:
    """D-15：只上不下、重复跑幂等。

    功能：先把 peak 刷到 1100，再用更低 close=1050 跑一次（仍高于初始但低于当前
        peak）→ is_new_peak 假 → 峰值仍是 1100、updated_at 仍是第一次的值；
        再用同价 1100 跑一次（gap=0）→ 同样不写。证明峰值不会被下移、也不会重复刷。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：仅内存库。
    """
    conn = _open_db()
    _seed_ratchet(conn, "600005", 1000)
    port_first = FakePort({"600005": _rising_bars("600005", "2026-12-11", 1100)})
    receipts1 = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600005", cost_px_cents=1000)],
        port_first,
        "2026-12-11",
        "2026-12-11 12:00:00",
    )
    assert len(receipts1) == 1
    after_first = _row(conn, "600005")
    assert after_first[0] == 1100

    # 第二次：close 低于当前 peak → 不写
    port_lower = FakePort({"600005": _rising_bars("600005", "2026-12-12", 1050)})
    receipts2 = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600005", cost_px_cents=1000)],
        port_lower,
        "2026-12-12",
        "2026-12-12 12:00:00",
    )
    assert receipts2 == []
    assert _row(conn, "600005") == after_first

    # 第三次：close 等于当前 peak → gap=0，也不写
    port_equal = FakePort({"600005": _rising_bars("600005", "2026-12-13", 1100)})
    receipts3 = refresh_ratchet(
        conn,
        "rightlong",
        [holding("600005", cost_px_cents=1000)],
        port_equal,
        "2026-12-13",
        "2026-12-13 12:00:00",
    )
    assert receipts3 == []
    assert _row(conn, "600005") == after_first
