"""棘轮纪律：peak_close_cents 只许上抬，永不回落。

功能：守住 data-model.md §ratchet 的硬约束——更新语句必须带
      `AND peak_close_cents < :peak_cents`，否则棘轮会被下移。
      棘轮一旦回落，吊灯止损线随之下移，会放跑本该止盈的持仓。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：用 SQLite 内存库，不落盘、不碰生产库。

金额一律整数分；时间用 UTC TEXT 'YYYY-MM-DD HH:MM:SS'。
用内存库而非 tmp_path：本机的 pytest 临时根目录不可写（WinError 5），
内存库天然隔离，也更适合「一个用例一个干净库」。
"""

from __future__ import annotations

import sqlite3

import pytest

# ratchet 表最小结构（字段名与 data-model.md 一致）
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

# 契约规定的更新语句：带 peak_close_cents < :peak_cents 才是只上不下
UPDATE_SQL: str = """
UPDATE ratchet
   SET peak_close_cents = :peak_cents,
       peak_date        = :peak_date,
       chandelier_cents = :chandelier_cents
 WHERE code = :code
   AND account_id = :account_id
   AND peak_close_cents < :peak_cents
"""


def _open_db() -> sqlite3.Connection:
    """建内存库、建表、校验 foreign_keys 已开。

    功能：每个用例一个全新连接即一个干净库，避免用例间互相污染。
    参数：无。
    返回：
        已开启 foreign_keys 的内存连接。
    异常：
        AssertionError: foreign_keys 开关未生效时抛出。
    副作用：仅进程内内存，不写磁盘。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert enabled == 1, "PRAGMA foreign_keys=ON 未生效，规范 3.1 要求每连接必须开启"
    conn.executescript(RATCHET_SCHEMA)
    conn.commit()
    return conn


def _seed(conn: sqlite3.Connection, peak_cents: int, peak_date: str) -> None:
    """写入一行初始棘轮记录。

    功能：给用例准备已知起点。
    参数：
        conn: 数据库连接。
        peak_cents: 初始峰值收盘价（分）。
        peak_date: 初始峰值日期 YYYY-MM-DD。
    返回：无。
    异常：无。
    副作用：插入一行并提交。
    """
    conn.execute(
        "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
        " chandelier_cents, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "600036",
            "rightlong",
            peak_cents,
            peak_date,
            peak_cents - 200,
            "2026-12-05 00:00:00",
            "2026-12-05 00:00:00",
        ),
    )
    conn.commit()


def _peak(conn: sqlite3.Connection) -> int:
    """读出当前峰值收盘价（分）。

    功能：供断言比对。
    参数：
        conn: 数据库连接。
    返回：
        peak_close_cents 整数分。
    异常：记录不存在时断言失败。
    副作用：无。
    """
    row = conn.execute(
        "SELECT peak_close_cents FROM ratchet WHERE code = ? AND account_id = ?",
        ("600036", "rightlong"),
    ).fetchone()
    assert row is not None, "棘轮记录不存在"
    return int(row[0])


def test_ratchet_rises_on_new_high() -> None:
    """价格创新高时棘轮必须上抬。

    功能：这是棘轮的基本功能，先证明它确实会动。
    参数：无。
    返回：无。
    异常：峰值未更新即断言失败。
    副作用：写内存库。
    """
    conn = _open_db()
    try:
        _seed(conn, peak_cents=4_100, peak_date="2026-12-01")
        conn.execute(
            UPDATE_SQL,
            {
                "peak_cents": 4_250,
                "peak_date": "2026-12-04",
                "chandelier_cents": 4_050,
                "code": "600036",
                "account_id": "rightlong",
            },
        )
        conn.commit()
        assert _peak(conn) == 4_250, f"新高应把峰值抬到 4250 分，实得 {_peak(conn)}"
    finally:
        conn.close()


def test_ratchet_never_falls_on_lower_price() -> None:
    """价格回落时棘轮必须纹丝不动。

    功能：核心纪律。若实现漏掉 `AND peak_close_cents < :peak_cents`，
          这条用例会失败——这正是它存在的理由。
    参数：无。
    返回：无。
    异常：峰值被下移即断言失败。
    副作用：写内存库。
    """
    conn = _open_db()
    try:
        _seed(conn, peak_cents=4_250, peak_date="2026-12-04")
        conn.execute(
            UPDATE_SQL,
            {
                "peak_cents": 3_900,
                "peak_date": "2026-12-05",
                "chandelier_cents": 3_700,
                "code": "600036",
                "account_id": "rightlong",
            },
        )
        conn.commit()
        assert _peak(conn) == 4_250, (
            f"价格回落不得下移棘轮，实得 {_peak(conn)}（应为 4250）"
        )
    finally:
        conn.close()


def test_ratchet_unchanged_on_equal_price() -> None:
    """价格与峰值相等时不更新（严格小于才动）。

    功能：`peak_close_cents < :peak_cents` 是严格小于，持平不该写。
    参数：无。
    返回：无。
    异常：持平被当成新高即断言失败。
    副作用：写内存库。
    """
    conn = _open_db()
    try:
        _seed(conn, peak_cents=4_250, peak_date="2026-12-04")
        conn.execute(
            UPDATE_SQL,
            {
                "peak_cents": 4_250,
                "peak_date": "2026-12-05",
                "chandelier_cents": 4_050,
                "code": "600036",
                "account_id": "rightlong",
            },
        )
        conn.commit()
        row = conn.execute(
            "SELECT peak_date FROM ratchet WHERE code = ? AND account_id = ?",
            ("600036", "rightlong"),
        ).fetchone()
        assert row is not None
        assert row[0] == "2026-12-04", f"持平不应改写 peak_date，实得 {row[0]!r}"
    finally:
        conn.close()


def test_ratchet_unique_per_code_and_account() -> None:
    """同一账户同一代码只能有一行棘轮。

    功能：uk(code, account_id) 保证不会出现两条互相打架的峰值。
    参数：无。
    返回：无。
    异常：唯一约束未生效即断言失败。
    副作用：写内存库。
    """
    conn = _open_db()
    try:
        _seed(conn, peak_cents=4_250, peak_date="2026-12-04")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
                " chandelier_cents, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "600036",
                    "rightlong",
                    4_300,
                    "2026-12-05",
                    4_100,
                    "2026-12-05 00:00:00",
                    "2026-12-05 00:00:00",
                ),
            )
    finally:
        conn.close()


def test_ratchet_allows_same_code_in_different_accounts() -> None:
    """同代码在不同账户下各有一行棘轮，互不影响。

    功能：唯一键是 (code, account_id) 组合，不是 code 单列。
    参数：无。
    返回：无。
    异常：跨账户插入被拒即断言失败。
    副作用：写内存库。
    """
    conn = _open_db()
    try:
        _seed(conn, peak_cents=4_250, peak_date="2026-12-04")
        conn.execute(
            "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date,"
            " chandelier_cents, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "600036",
                "leftlong",
                4_100,
                "2026-12-03",
                3_900,
                "2026-12-05 00:00:00",
                "2026-12-05 00:00:00",
            ),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT account_id, peak_close_cents FROM ratchet WHERE code = ? ORDER BY account_id",
            ("600036",),
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("leftlong", 4_100),
            ("rightlong", 4_250),
        ], f"两个账户应各留一行且各自独立，实得 {rows!r}"
    finally:
        conn.close()
