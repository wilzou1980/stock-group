"""`stockgroup/ui/sources.py::_latest_daily_trade_date` 的取数口径单测。

2026-12-21 复查：真库上 `SELECT MAX(trade_date) FROM bar WHERE kind='daily'`
无法用 (kind, code, trade_date) 唯一索引直接取 MAX，会扫全表（2,901,056 行 ≈20 s），
首页要调用两次 → ≈40 s。改为走 idx_bar_trade_date 倒序取首行（≈0.24 s）。
本文件锁住三件事：结果与 MAX 口径一致；索引缺失时退回 MAX 仍正确；无 daily 行返回 None。

全部用内存库（`:memory:`）：本机沙箱下 `tmp_path` 与 `data/tmp` 建库都会 WinError 5，
而本用例只验证 SQL 口径，不需要落盘文件。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup.ui.sources import _latest_daily_trade_date


def _make_conn(*, with_index: bool, rows: str) -> sqlite3.Connection:
    """造一个内存 bar 表。

    参数：
        with_index: 是否建 idx_bar_trade_date（模拟真库 / 老库两种形态）。
        rows: 逗号分隔的 VALUES 片段，形如 `('daily','600000','2026-12-18')`。
    返回：已建表并灌好行的内存连接。
    异常：无。
    副作用：只在内存里建表，不写盘。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE bar (kind TEXT NOT NULL, code TEXT NOT NULL, trade_date TEXT NOT NULL)"
    )
    conn.execute(f"INSERT INTO bar VALUES {rows}")
    if with_index:
        conn.execute("CREATE INDEX idx_bar_trade_date ON bar(trade_date)")
    conn.commit()
    return conn


def test_helper_matches_max_query_when_index_exists() -> None:
    """有 trade_date 索引时，快路径结果必须与 MAX(trade_date) 完全一致。"""
    conn = _make_conn(
        with_index=True,
        rows="('daily','600000','2026-12-17'),('etf','510300','2026-12-18'),"
        "('daily','600000','2026-12-18')",
    )
    try:
        fast = _latest_daily_trade_date(conn)
        slow = conn.execute(
            "SELECT MAX(trade_date) FROM bar WHERE kind='daily'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert fast == slow == "2026-12-18"


def test_helper_uses_index_desc_path_when_index_exists() -> None:
    """有索引时必须真走 idx_bar_trade_date 倒序 LIMIT 1，不能悄悄退回 MAX 全表。"""
    conn = _make_conn(
        with_index=True,
        rows="('daily','600000','2026-12-17'),('daily','600001','2026-12-18')",
    )
    sqls: list[str] = []
    conn.set_trace_callback(sqls.append)
    try:
        assert _latest_daily_trade_date(conn) == "2026-12-18"
    finally:
        conn.close()
    bar_sqls = [s for s in sqls if "idx_bar_trade_date" in s or "MAX(" in s]
    assert any("INDEXED BY idx_bar_trade_date" in s for s in bar_sqls), bar_sqls
    assert not any("MAX(" in s for s in bar_sqls), bar_sqls


def test_helper_ignores_non_daily_rows_with_newer_date() -> None:
    """etf/index 行的日期再新，也不能盖过 daily 的最大交易日。"""
    conn = _make_conn(
        with_index=True,
        rows="('daily','600000','2026-12-17'),('etf','510300','2026-12-18'),"
        "('index','000001','2026-12-19')",
    )
    try:
        assert _latest_daily_trade_date(conn) == "2026-12-17"
    finally:
        conn.close()


def test_helper_falls_back_when_index_missing() -> None:
    """索引缺失时必须退回 MAX 全表查询，不能抛 sqlite3.OperationalError。"""
    conn = _make_conn(
        with_index=False,
        rows="('daily','600000','2026-12-17'),('daily','600001','2026-12-18')",
    )
    try:
        assert _latest_daily_trade_date(conn) == "2026-12-18"
    finally:
        conn.close()


def test_helper_returns_none_without_daily_rows() -> None:
    """只有 etf/index 行时返回 None，由调用方回退成服务器当日。"""
    conn = _make_conn(with_index=True, rows="('etf','510300','2026-12-18')")
    try:
        assert _latest_daily_trade_date(conn) is None
    finally:
        conn.close()
