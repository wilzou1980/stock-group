"""W55 独立复验：`close_reason` 清仓原因枚举列（Q-36/Q-37）六项验收。

功能：
    独立于后端开发工程师自测，自造场景重跑 006 迁移落库、CHECK 约束、甲乙分流与常量导出，
    用真实输出核对 W55 派单的 V-1~V-6。不抄开发自测数字；临时库走工作区内路径，
    不碰 `data/stockgroup.db`。本文件只验证，不改任何 `stockgroup/` 实现代码。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：在 `data/_w55_verify/` 下建临时库，用例结束后逐个删除。

依据：`docs/规范/团队协作规范_20261207.md` §5（E-01~E-04）；
      `docs/决策/拍板记录_20261207_Q36_Q37.md` §三；
      `stockgroup/data/migrations/006_给成交加清仓原因.sql`；派工 W55。
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import uuid
from datetime import date
from pathlib import Path

import pytest
from _trader_helpers import FakeData, ProbeTrader, bar, holding  # type: ignore[import-not-found]  # 同目录测试模块，无包结构

from stockgroup import config
from stockgroup.account.models import (
    CLOSE_REASON_ACTIVE_STOP,
    CLOSE_REASON_CHANDELIER,
    CLOSE_REASON_DELIST,
    CLOSE_REASON_LOGIC,
    CLOSE_REASON_ST,
    CLOSE_REASONS,
    OP_TYPE_STOP_LOSS,
    VALID_CLOSE_REASONS,
)
from stockgroup.cli import commands as cli_commands
from stockgroup.data import db as db_mod
from stockgroup.traders.types import ExitDecision

# 临时库目录：pytest 的 tmp_path 在本机被沙箱 ACL 拒（WinError 5），故自建工作区内路径
VERIFY_DIR: Path = Path("data/_w55_verify")

# 迁移目录里的 .sql 文件数，就是首次 init 应登记的 schema_version
MIGRATION_FILES: tuple[Path, ...] = tuple(sorted(config.MIGRATIONS_DIR.glob("*.sql")))

# CHECK 该拦住的非法值：含近似值、特殊字、空白与非枚举的 op_type 值
INVALID_REASONS: tuple[str, ...] = ("主动止损2", "", "x", " 空格 ", "止损", "吊灯")

# 乙场景：最低价 3900 < 5% 线 4750（成本 5000），触发乙
LOW_BARS: tuple[dict[str, int], ...] = tuple(
    bar(4000, 4100, 3900, 3950) for _ in range(3)
)

# 甲场景：收盘 4900 连续 3 日低于各结构线，最低价 4800 > 5% 线 4750，不触发乙
MID_BARS: tuple[dict[str, int], ...] = tuple(
    bar(4900, 4950, 4800, 4900) for _ in range(3)
)

# 四条分流路径：(source, cost, stop, neckline, chandelier, bars, expected_reason)
EXIT_SCENARIOS: tuple[
    tuple[str, int, int, int, int, tuple[dict[str, int], ...], str], ...
] = (
    ("乙-5%线", 5000, 6000, 0, 0, LOW_BARS, CLOSE_REASON_ACTIVE_STOP),
    ("甲-止损价", 5000, 6000, 0, 0, MID_BARS, CLOSE_REASON_ACTIVE_STOP),
    ("甲-颈线", 5000, 0, 5200, 0, MID_BARS, CLOSE_REASON_ACTIVE_STOP),
    ("甲-吊灯", 5000, 0, 0, 5500, MID_BARS, CLOSE_REASON_CHANDELIER),
)

# 开发师交付的测试文件（只读检查，不修改）
DEV_TEST_FILE: Path = Path(__file__).with_name("test_close_reason.py")


def _new_db_path() -> Path:
    """在自建目录里申请一个唯一库路径。

    功能：每个用例独立库，避免相互污染；用 uuid 后缀消除并发命名冲突。
    参数：无。
    返回：尚未创建的 .db 路径。
    异常：目录不可写时抛 OSError。
    副作用：确保 `data/_w55_verify/` 存在。
    """
    VERIFY_DIR.mkdir(parents=True, exist_ok=True)
    return VERIFY_DIR / f"w55_{uuid.uuid4().hex[:8]}.db"


def _clean_db(path: Path) -> None:
    """删除临时库及其 WAL/SHM 旁文件。

    功能：避免验证产物污染工作区；三个文件都不存在时静默通过。
    参数：
        path: _new_db_path() 给出的库路径。
    返回：无。
    异常：文件被占用时抛 OSError（不吞异常，按 E-03）。
    副作用：删除三个文件。
    """
    for candidate in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        candidate.unlink(missing_ok=True)


def _init_db(path: Path) -> None:
    """在指定库路径上执行一次 `init`。

    功能：走真实 CLI 命令函数，而不是手工执行 SQL，确保验的是交付路径。
    参数：
        path: 目标库路径。
    返回：无。
    异常：迁移失败时由命令函数抛出。
    副作用：建库建表并登记 schema_version。
    """
    cli_commands.cmd_init(argparse.Namespace(db=str(path)))


def test_v1_first_init_reports_version_and_table_count(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """V-1a：首次 init 输出 schema_version 与 tables，数字从库里数而非写死。

    功能：
        `schema_version` 应为迁移文件数，`tables` 应等于 `count_user_tables()`。
        不写死 6/8——判据型数字写死会让新增迁移后测试变成假绿灯。

    参数：
        capsys: 捕获 init 的标准输出。
    返回：无。
    异常：输出缺字段或数字不符时断言失败。
    副作用：建临时库并删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        out = capsys.readouterr().out
        conn = db_mod.connect(str(path))
        actual_tables = db_mod.count_user_tables(conn)
        conn.close()

        assert f"schema_version={len(MIGRATION_FILES)}" in out, (
            f"首次 init 应报 schema_version={len(MIGRATION_FILES)}，实际输出：{out}"
        )
        assert f"tables={actual_tables}" in out, (
            f"首次 init 的 tables 应等于 count_user_tables()={actual_tables}，实际输出：{out}"
        )
    finally:
        _clean_db(path)


def test_v1_second_init_is_noop_and_verified(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """V-1b：第二次 init 报 `(existing, verified)`，且不重复登记迁移。

    功能：幂等判据。重复执行既不能多建表，也不能往 schema_version 塞重复行。
    参数：
        capsys: 捕获两次 init 的输出。
    返回：无。
    异常：二次输出不符或登记行数变化时断言失败。
    副作用：建临时库并删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        capsys.readouterr()
        _init_db(path)
        out = capsys.readouterr().out

        assert "(existing, verified)" in out, f"二次 init 应报幂等，实际输出：{out}"
        conn = db_mod.connect(str(path))
        rows = conn.execute(
            f"SELECT version, count(*) AS n FROM {db_mod.SCHEMA_VERSION_TABLE} GROUP BY version"
        ).fetchall()
        conn.close()
        assert len(rows) == len(MIGRATION_FILES), (
            f"登记版本数 {len(rows)}，应为迁移文件数 {len(MIGRATION_FILES)}"
        )
        assert all(int(row["n"]) == 1 for row in rows), (
            f"出现重复登记：{[(row['version'], row['n']) for row in rows]}"
        )
    finally:
        _clean_db(path)


def test_v2_close_reason_is_last_text_column() -> None:
    """V-2a：close_reason 是 trade 表最后一列，类型 TEXT，允许 NULL。

    功能：
        006 迁移用 ALTER TABLE ADD COLUMN，新列必在末尾；存量行没有原因，故必须
        允许 NULL，否则旧数据插不进去。

    参数：无。
    返回：无。
    异常：列位置/类型/notnull 不符时断言失败。
    副作用：建临时库并删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        conn = db_mod.connect(str(path))
        columns = conn.execute("PRAGMA table_info(trade)").fetchall()
        conn.close()

        assert len(columns) == 17, (
            f"trade 应有 17 列（原 16 + close_reason），实际 {len(columns)}"
        )
        last = columns[-1]
        assert last["name"] == "close_reason", (
            f"最后一列应为 close_reason，实际 {last['name']}"
        )
        assert int(last["cid"]) == 16, (
            f"close_reason 的 cid 应为 16，实际 {last['cid']}"
        )
        assert str(last["type"]).upper() == "TEXT", (
            f"类型应为 TEXT，实际 {last['type']}"
        )
        assert int(last["notnull"]) == 0, "存量行无原因值，close_reason 必须允许 NULL"
    finally:
        _clean_db(path)


def test_v2_check_constraint_lists_all_five_reasons() -> None:
    """V-2b：CHECK 约束文本逐字包含五个枚举值，且没有名字（ALTER 加的）。

    功能：
        006 的列级内联 CHECK 不带约束名，验收只能按文本核对，不许按
        `ck_trade_close_reason` 断言——那是 003 建表时表级约束的写法，用在这里必失败。

    参数：无。
    返回：无。
    异常：缺任一枚举字面量时断言失败。
    副作用：建临时库并删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        conn = db_mod.connect(str(path))
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'trade'"
        ).fetchone()
        conn.close()

        assert row is not None, "trade 表定义不存在"
        ddl = str(row["sql"])
        for reason in CLOSE_REASONS:
            assert f"'{reason}'" in ddl, f"CHECK 约束缺枚举值 {reason!r}；DDL：{ddl}"
        assert "ck_trade_close_reason" not in ddl, "ALTER 加的列级 CHECK 不应有名字"
    finally:
        _clean_db(path)


@pytest.mark.parametrize("reason", (*CLOSE_REASONS, None))
def test_v3_check_accepts_valid_reasons(reason: str | None) -> None:
    """V-3a：五个合法值加 NULL 都能插入，证明 CHECK 没有误拦。

    功能：逐值参数化，任何一值被拒都单独报出是哪个，便于定位 CHECK 文本写错。
    参数：
        reason: 五个枚举值之一或 None。
    返回：无。
    异常：合法值被拒时断言失败。
    副作用：建临时库、插一行、删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        conn = db_mod.connect(str(path))
        try:
            conn.execute(
                "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents, "
                "fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at, "
                "close_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "leftlong",
                    "600036",
                    "测试",
                    "卖出",
                    100,
                    1000,
                    0,
                    0,
                    "2026-12-07",
                    OP_TYPE_STOP_LOSS,
                    "x",
                    "2026-12-07 00:00:00",
                    "2026-12-07 00:00:00",
                    reason,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    finally:
        _clean_db(path)


@pytest.mark.parametrize("reason", INVALID_REASONS)
def test_v3_check_rejects_invalid_reasons(reason: str) -> None:
    """V-3b：非法值必须被 CHECK 拦住，且错误信息要指到 close_reason。

    功能：
        拦不住就等于没有约束——写错的字符串会落库，复盘统计必然分裂。
        这里把「空串」与「空白串」也纳入，确认 R-03 之外的取值无法蒙混过关。

    参数：
        reason: 非法值。
    返回：无。
    异常：非法值插入成功或错误信息不含列名时断言失败。
    副作用：建临时库、尝试插一行、删除。
    """
    path = _new_db_path()
    try:
        _init_db(path)
        conn = db_mod.connect(str(path))
        try:
            with pytest.raises(sqlite3.IntegrityError) as excinfo:
                conn.execute(
                    "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents, "
                    "fee_cents, tax_cents, trade_date, op_type, reason, created_at, updated_at, "
                    "close_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "leftlong",
                        "600036",
                        "测试",
                        "卖出",
                        100,
                        1000,
                        0,
                        0,
                        "2026-12-07",
                        OP_TYPE_STOP_LOSS,
                        "x",
                        "2026-12-07 00:00:00",
                        "2026-12-07 00:00:00",
                        reason,
                    ),
                )
                conn.commit()
            assert "close_reason" in str(excinfo.value), (
                f"错误信息应指到 close_reason，实际：{excinfo.value}"
            )
        finally:
            conn.rollback()
            conn.close()
    finally:
        _clean_db(path)


def _decision_for(
    cost: int,
    stop: int,
    neckline: int,
    chandelier: int,
    bars: tuple[dict[str, int], ...],
) -> ExitDecision:
    """按给定结构线参数跑一次 `apply_stops`，取回唯一离场判定。

    功能：自造持仓与日 K，走真实 `TraderBase.apply_stops`，不依赖任何外部数据文件。
    参数：
        cost: 含费成本价（分）。
        stop: 止损价线（分），0 表示不参与。
        neckline: 形态颈线（分），0 表示不参与。
        chandelier: 吊灯线（分），0 表示不设。
        bars: 连续 3 根日 K。
    返回：唯一的离场判定。
    异常：判定数不为 1 时抛 AssertionError。
    副作用：建一个内存 ratchet 表，只写入吊灯线一行。
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE ratchet (code TEXT, account_id TEXT, chandelier_cents INTEGER)"
    )
    if chandelier:
        conn.execute(
            "INSERT INTO ratchet (code, account_id, chandelier_cents) VALUES (?, ?, ?)",
            ("600036", "rightlong", chandelier),
        )
    conn.commit()

    item = holding(
        "600036", cost_px_cents=cost, stop_price_cents=stop, buy_date="2026-11-01"
    )
    item.neckline_cents = neckline
    trader = ProbeTrader()
    trader.conn = conn
    decisions = trader.apply_stops(
        [item], date(2026, 12, 7), FakeData({"600036": list(bars)})
    )

    assert len(decisions) == 1, (
        f"场景应产出 1 条离场判定，实际 {len(decisions)}：{decisions}"
    )
    return decisions[0]


@pytest.mark.parametrize(
    ("source", "cost", "stop", "neckline", "chandelier", "bars", "expected_reason"),
    EXIT_SCENARIOS,
)
def test_v4_apply_stops_routes_close_reason(
    source: str,
    cost: int,
    stop: int,
    neckline: int,
    chandelier: int,
    bars: tuple[dict[str, int], ...],
    expected_reason: str,
) -> None:
    """V-4：乙、甲止损价线、甲颈线填「主动止损」，甲吊灯填「吊灯离场」。

    功能：
        Q-36 要求主动止损与吊灯离场分开统计；Q-37 要求吊灯离场仍归止损、进禁买期，
        所以四条路径的 `op_type` 必须一律是「止损」，一个字都不能改。

    参数：
        source: 期望的触发来源。
        cost/stop/neckline/chandelier: 结构线参数。
        bars: 日 K。
        expected_reason: 期望的 close_reason。
    返回：无。
    异常：来源、原因或 op_type 不符时断言失败。
    副作用：见 _decision_for()。
    """
    decision = _decision_for(cost, stop, neckline, chandelier, bars)

    assert decision.source == source, f"来源应为 {source}，实际 {decision.source}"
    assert decision.close_reason == expected_reason, (
        f"{source} 的 close_reason 应为 {expected_reason}，实际 {decision.close_reason}"
    )
    assert decision.op_type == OP_TYPE_STOP_LOSS, (
        f"{source} 的 op_type 应保持「止损」，实际 {decision.op_type}"
    )


def test_v5_constants_and_exit_decision_field() -> None:
    """V-5：五个常量、集合与 `ExitDecision.close_reason` 字段都在对外面上。

    功能：
        常量写在 models 里但没从 `account` 包导出，调用方就得直接摸子模块；
        `ExitDecision` 少字段则分流结果无处承接。两处都要验。

    参数：无。
    返回：无。
    异常：缺导出、取值不符或缺字段时断言失败。
    副作用：无（只读）。
    """
    import stockgroup.account as account_pkg

    assert CLOSE_REASONS == (
        CLOSE_REASON_ACTIVE_STOP,
        CLOSE_REASON_CHANDELIER,
        CLOSE_REASON_ST,
        CLOSE_REASON_DELIST,
        CLOSE_REASON_LOGIC,
    ), f"五值顺序与迁移 CHECK 不一致：{CLOSE_REASONS}"
    assert VALID_CLOSE_REASONS == frozenset(CLOSE_REASONS), (
        "VALID_CLOSE_REASONS 应与五值集合相同"
    )
    for name in (
        "CLOSE_REASON_ACTIVE_STOP",
        "CLOSE_REASON_CHANDELIER",
        "CLOSE_REASON_ST",
        "CLOSE_REASON_DELIST",
        "CLOSE_REASON_LOGIC",
        "CLOSE_REASONS",
        "VALID_CLOSE_REASONS",
    ):
        assert hasattr(account_pkg, name), f"stockgroup.account 未导出 {name}"
    assert "close_reason" in ExitDecision.__dataclass_fields__, (
        "ExitDecision 缺 close_reason 字段"
    )


def test_v6_dev_test_has_no_forged_assertions() -> None:
    """V-6：开发师交付的测试里没有 skip/xfail，也没有被注释掉的断言。

    功能：按 E-03，伪造证据比测试失败更严重。这里只做静态检查，不改该文件。
    参数：无。
    返回：无。
    异常：出现 skip/xfail 或注释断言时断言失败。
    副作用：只读一个文件。
    """
    source = DEV_TEST_FILE.read_text(encoding="utf-8")

    assert "skip" not in source.lower(), f"{DEV_TEST_FILE} 含 skip 字样"
    assert "xfail" not in source.lower(), f"{DEV_TEST_FILE} 含 xfail 字样"
    commented = re.findall(r"^\s*#\s*assert\b", source, flags=re.MULTILINE)
    assert not commented, f"{DEV_TEST_FILE} 含注释掉的断言：{commented[:3]}"
