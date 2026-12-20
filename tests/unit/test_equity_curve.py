"""W121 A 段 + W279：资金曲线建表（016 口径）、每日快照幂等、净值序列读取器。

功能：
    用「现建临时库 + 全量迁移」钉住四件事：
    ① 016 迁移把 `equity_curve` 重建为八列（id / created_at / updated_at 三件套齐备）、
       `id` 为 INTEGER 主键、`account_id + trade_date` 唯一、外键挂 account；
    ② `_write_equity_snapshot` 同一交易日跑两次，行数不变、数值一致（UPSERT 覆盖）；
    ③ 持仓市值 = Σ(数量 × 当日收盘)，无持仓记 0；当日无收盘价先取该日前最近一个
       有效收盘价，连历史收盘价都没有才按成本价兜底，两类笔数分开返回；
    ④ `read_equity_series` 空表如实报「未落库」，有数据按三账户合计算净值百分比。
    测试只写 `tmp_path` 下的库，不碰真实 `data/`。

设计：
    迁移全量现跑（`db.apply_migrations`）而不是手抄建表语句——要钉的是迁移文件本身；
    造数只造本模块关心的 `account` / `holding` / `bar` 三张表，冻结时刻与日期。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.data import db
from stockgroup.pipeline.runner import _write_equity_snapshot
from stockgroup.ui import sources

# 快照覆盖的交易日（与造数日一致，避免「今天」引入不确定性）
TRADE_DATE: str = "2026-12-19"
# 造数用固定时刻，UTC TEXT 格式
NOW: str = "2026-12-19 11:30:00"
# 单账户本金 200,000 元 = 20,000,000 分（002 迁移建表即写入）
PRINCIPAL: int = 20_000_000


def _new_db(path: Path) -> sqlite3.Connection:
    """在 `path` 上现建一个走完全部迁移的库。

    功能：
        调生产同一个迁移执行器，让 015 与之前十四个文件一起落地。

    参数：
        path: 临时库文件路径。

    返回：
        已打开、`row_factory` 为 `sqlite3.Row` 的连接。

    异常：
        sqlite3.Error: 迁移 SQL 或目录有问题时原样抛出，不吞。

    副作用：在 `path` 建库并写 schema。
    """
    conn = db.connect(path)
    db.apply_migrations(conn, config.MIGRATIONS_DIR)
    return conn


def _add_holding(
    conn: sqlite3.Connection, account_id: str, qty: int, cost_px_cents: int
) -> None:
    """给账户加一条持仓（只填快照用得到的列）。

    功能：
        造一只 600000 的持仓，成本价与股数由用例给定。

    参数：
        conn: 已迁移的库连接。
        account_id: 账户 id（rightlong / leftlong / right）。
        qty: 持仓股数（表上有 CHECK qty > 0）。
        cost_px_cents: 含费成本价，单位分。

    返回：无。

    异常：
        sqlite3.IntegrityError: 同账户同票重复插入时抛出。

    副作用：写 holding 一行。
    """
    conn.execute(
        "INSERT INTO holding (code, account_id, name, qty, cost_total_cents, "
        "cost_px_cents, stop_price_cents, buy_date, created_at, updated_at) "
        "VALUES ('600000', ?, '浦发银行', ?, ?, ?, 900, '2026-12-01', ?, ?)",
        (account_id, qty, qty * cost_px_cents, cost_px_cents, NOW, NOW),
    )


def _add_bar(
    conn: sqlite3.Connection, close_cents: int, trade_date: str = TRADE_DATE
) -> None:
    """给 600000 补一根某日日 K（开高低都取收盘价，本模块只看收盘）。

    功能：
        让快照能取到「当日最新价」或「之前某日的收盘价」。

    参数：
        conn: 已迁移的库连接。
        close_cents: 当日收盘价，单位分。
        trade_date: bar 的交易日，缺省为快照日 TRADE_DATE。

    返回：无。

    异常：无（唯一键冲突时由 SQLite 抛）。

    副作用：写 bar 一行。
    """
    conn.execute(
        "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, "
        "low_cents, close_cents, vol, created_at, updated_at) "
        "VALUES ('600000', 'daily', ?, ?, ?, ?, ?, 1000, ?, ?)",
        (trade_date, close_cents, close_cents, close_cents, close_cents, NOW, NOW),
    )


def _rows(conn: sqlite3.Connection) -> list[tuple[str, str, int, int, int]]:
    """按账户 id 取出 equity_curve 全部行，供数值比对。

    功能：
        一次性把五列拉成元组列表，避免用例里重复写 SQL。

    参数：
        conn: 已迁移的库连接。

    返回：
        [(account_id, trade_date, cash_cents, market_value_cents, total_asset_cents)]。

    异常：无。

    副作用：无（只读）。
    """
    return [
        (row[0], row[1], row[2], row[3], row[4])
        for row in conn.execute(
            "SELECT account_id, trade_date, cash_cents, market_value_cents, "
            "total_asset_cents FROM equity_curve ORDER BY account_id"
        ).fetchall()
    ]


def test_016迁移重建出八列主键唯一约束与外键(tmp_path: Path) -> None:
    """016 迁移：八列齐备、id 为 INTEGER 主键、(account_id, trade_date) 唯一、外键指向 account。"""
    conn = _new_db(tmp_path / "equity.db")
    try:
        columns = [
            (row[1], row[2], row[5])
            for row in conn.execute("PRAGMA table_info(equity_curve)").fetchall()
        ]
        assert columns == [
            ("id", "INTEGER", 1),
            ("account_id", "TEXT", 0),
            ("trade_date", "TEXT", 0),
            ("cash_cents", "INTEGER", 0),
            ("market_value_cents", "INTEGER", 0),
            ("total_asset_cents", "INTEGER", 0),
            ("created_at", "TEXT", 0),
            ("updated_at", "TEXT", 0),
        ]
        # 具名唯一约束出现在表 SQL 里；SQLite 对内联 UNIQUE 约束的自动索引不改名为约束名
        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'equity_curve'"
        ).fetchone()[0]
        assert "uk_equity_curve_account_trade_date" in table_sql
        unique_indexes = [
            row[1]
            for row in conn.execute("PRAGMA index_list(equity_curve)").fetchall()
            if row[2] == 1
        ]
        assert len(unique_indexes) == 1
        unique_cols = [
            row[2]
            for row in conn.execute(
                "PRAGMA index_info(%s)" % unique_indexes[0]
            ).fetchall()
        ]
        assert unique_cols == ["account_id", "trade_date"]
        # 同一账户同一交易日重复插入必须被唯一约束拦住
        conn.execute(
            "INSERT INTO equity_curve (account_id, trade_date, cash_cents, "
            "market_value_cents, total_asset_cents, created_at, updated_at) "
            "VALUES ('rightlong', ?, 0, 0, 0, ?, ?)",
            (TRADE_DATE, NOW, NOW),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO equity_curve (account_id, trade_date, cash_cents, "
                "market_value_cents, total_asset_cents, created_at, updated_at) "
                "VALUES ('rightlong', ?, 0, 0, 0, ?, ?)",
                (TRADE_DATE, NOW, NOW),
            )
        # id 由主键自动分配，插入不指定 id 也有值
        assigned = conn.execute(
            "SELECT id FROM equity_curve WHERE account_id = 'rightlong' AND trade_date = ?",
            (TRADE_DATE,),
        ).fetchone()[0]
        assert assigned == 1
        fks = conn.execute("PRAGMA foreign_key_list(equity_curve)").fetchall()
        assert len(fks) == 1
        assert fks[0][2] == "account"
        assert (fks[0][3], fks[0][4]) == ("account_id", "id")
    finally:
        conn.close()


def test_同日跑两次行数不变且数值一致(tmp_path: Path) -> None:
    """同一交易日重跑：三行不变，现金/市值/总资产逐值相等（UPSERT 幂等）。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        _add_holding(conn, "rightlong", 100, 1000)
        _add_bar(conn, 1100)
    finally:
        conn.close()

    assert _write_equity_snapshot(db_path, TRADE_DATE) == (0, 0)
    first = _rows(db.connect(db_path))
    conn = db.connect(db_path)
    try:
        assert _write_equity_snapshot(db_path, TRADE_DATE) == (0, 0)  # 重跑走 DO UPDATE
    finally:
        conn.close()
    second = _rows(db.connect(db_path))

    assert len(first) == 3, "三账户各一行"
    assert first == second, "重跑不得改变行数与数值"
    # 右长：现金未被快照改动 20,000,000；市值 100 × 1100 = 110,000；总资产 20,110,000
    right = next(row for row in first if row[0] == "rightlong")
    assert right == ("rightlong", TRADE_DATE, PRINCIPAL, 110_000, PRINCIPAL + 110_000)
    # 两个空仓账户：市值 0，总资产等于现金
    for account_id in ("leftlong", "right"):
        row = next(item for item in first if item[0] == account_id)
        assert row[2:] == (PRINCIPAL, 0, PRINCIPAL)


def test_现金变动后重跑按主键覆盖不新增(tmp_path: Path) -> None:
    """快照是「当日照片」：现金变了重跑就覆盖同一行，行数仍是三。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 5_000_000 WHERE id = 'rightlong'"
        )
        _add_holding(conn, "rightlong", 100, 1000)
        _add_bar(conn, 1100)
    finally:
        conn.close()

    _write_equity_snapshot(db_path, TRADE_DATE)
    conn = db.connect(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 4_000_000 WHERE id = 'rightlong'"
        )
    finally:
        conn.close()
    _write_equity_snapshot(db_path, TRADE_DATE)

    rows = _rows(db.connect(db_path))
    assert len(rows) == 3
    right = next(row for row in rows if row[0] == "rightlong")
    assert right == ("rightlong", TRADE_DATE, 4_000_000, 110_000, 4_110_000)


def test_无持仓市值为零(tmp_path: Path) -> None:
    """空仓账户：市值写 0，总资产等于现金（不写 NULL、不省略行）。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 19_500_000 WHERE id = 'leftlong'"
        )
    finally:
        conn.close()

    assert _write_equity_snapshot(db_path, TRADE_DATE) == (0, 0)
    rows = {row[0]: row for row in _rows(db.connect(db_path))}
    assert rows["leftlong"] == (
        "leftlong", TRADE_DATE, 19_500_000, 0, 19_500_000
    )


def test_当日无收盘价有历史收盘按最近收盘价计值并报笔数(tmp_path: Path) -> None:
    """持仓有、当日 bar 缺、前一日有收盘价：按最近有效收盘价计价，返回 (1, 0)。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 5_000_000 WHERE id = 'rightlong'"
        )
        _add_holding(conn, "rightlong", 200, 950)
        # 当日 bar 故意不写；前一日（2026-12-18）有一根收盘 1000 分的日 K
        _add_bar(conn, 1000, "2026-12-18")
    finally:
        conn.close()

    last_close, cost_fallback = _write_equity_snapshot(db_path, TRADE_DATE)
    assert (last_close, cost_fallback) == (1, 0), "有历史收盘价只能记最近收盘类笔数"
    rows = {row[0]: row for row in _rows(db.connect(db_path))}
    # 用最近收盘 1000 分而不是成本 950 分：200 × 1000 = 200,000 分
    assert rows["rightlong"] == ("rightlong", TRADE_DATE, 5_000_000, 200_000, 5_200_000)


def test_当日与历史都无收盘价按成本价兜底并报笔数(tmp_path: Path) -> None:
    """持仓有、当日与历史都没有 bar：按 cost_px_cents 计价，返回 (0, 1)。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 5_000_000 WHERE id = 'rightlong'"
        )
        _add_holding(conn, "rightlong", 200, 950)
        # 故意不写当日 bar，也不写任何历史 bar
    finally:
        conn.close()

    last_close, cost_fallback = _write_equity_snapshot(db_path, TRADE_DATE)
    assert (last_close, cost_fallback) == (0, 1), "无历史收盘价才退成本价，笔数如实报"
    rows = {row[0]: row for row in _rows(db.connect(db_path))}
    # 200 × 950 = 190,000 分
    assert rows["rightlong"] == ("rightlong", TRADE_DATE, 5_000_000, 190_000, 5_190_000)


def test_read_equity_series_空表如实报未落库(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表建了但没数据：返回固定未落库空态，不造假点。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", db_path)

    assert sources.read_equity_series() == {
        "ok": False,
        "points": [],
        "error": "净值序列尚未落库",
    }


def test_read_equity_series_库不存在如实报路径(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库文件不存在：ok=False，错误里带路径，便于运维定位。"""
    missing = tmp_path / "nope.db"
    monkeypatch.setattr(config, "DB_PATH", missing)

    result = sources.read_equity_series()
    assert result["ok"] is False
    assert result["points"] == []
    assert "数据库不存在" in str(result["error"])


def test_read_equity_series_按日聚合算净值百分比(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三账户合计 45,110,000 / 本金 60,000,000 → 净值 -24.82%。"""
    db_path = tmp_path / "equity.db"
    conn = _new_db(db_path)
    try:
        conn.execute(
            "UPDATE account SET cash_cents = 5_000_000 WHERE id = 'rightlong'"
        )
        _add_holding(conn, "rightlong", 100, 1000)
        _add_bar(conn, 1100)
    finally:
        conn.close()
    _write_equity_snapshot(db_path, TRADE_DATE)
    monkeypatch.setattr(config, "DB_PATH", db_path)

    result = sources.read_equity_series()
    assert result["ok"] is True
    assert result["error"] is None
    assert result["points"] == [
        {
            "date": TRADE_DATE,
            "total_asset_cents": 45_110_000,
            "nav_pct": "-24.82%",
        }
    ]
