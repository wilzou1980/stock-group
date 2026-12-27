"""迁移执行器 `stockgroup.data.db.apply_migrations` 的幂等性与整文件回滚。

功能：守住规范 3.1-2「一个迁移文件一个事务，失败整文件回滚，不留半套表」，
      以及 `init` 的幂等要求（重跑返回 `(existing, verified)`，不得重复建表）。
      这两条是灌库与每日流水线的前置：迁移一旦半成品，后续所有金额与持仓都是脏的。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：用 `:memory:` 库，不落盘、不产生临时目录。

依据：规范 v1.1 §3.1；data-model.md 七张业务表 + schema_version；
      specs/001-stockgroup-pipeline/quickstart.md 的 `init` 幂等期望。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from stockgroup.data.db import (
    SCHEMA_VERSION_TABLE,
    MigrationError,
    apply_migrations,
    connect,
    count_user_tables,
)

# 仓库根：tests/unit/ 往上两级
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 包内真实迁移目录：四个脚本，建 bar/account/trade/holding/ratchet/stopcount/caliber 七张表
REAL_MIGRATIONS_DIR: Path = PROJECT_ROOT / "stockgroup" / "data" / "migrations"

# 半途失败迁移样本目录：第一条建表成功、第二条报错
BROKEN_MIGRATIONS_DIR: Path = (
    PROJECT_ROOT / "tests" / "fixtures" / "db_migrations_broken"
)

# 正常迁移样本目录：一个合法建表脚本，用于验证「单文件成功」路径
OK_MIGRATIONS_DIR: Path = PROJECT_ROOT / "tests" / "fixtures" / "db_migrations"

# 文件名缺数字序号前缀的样本目录：用于验证执行器显式拒绝
NOPREFIX_MIGRATIONS_DIR: Path = (
    PROJECT_ROOT / "tests" / "fixtures" / "db_migrations_noprefix"
)

# 七个迁移脚本建出的业务表名（schema_version 之外）
BUSINESS_TABLES: tuple[str, ...] = (
    "bar",
    "account",
    "trade",
    "holding",
    "ratchet",
    "stopcount",
    "caliber",
)


def _connect_memory() -> sqlite3.Connection:
    """建一个内存库连接（已开外键、关隐式事务）。

    功能：
        迁移用例必须在干净库上跑，内存库既不落盘也不会因临时目录不可写而失败
        （本机 pytest 临时根目录不可写，见 docs/测试/ 报告）。

    参数：无。
    返回：配置好的内存连接。
    异常：无。
    副作用：无。
    """
    return connect(":memory:")


def _table_names(conn: sqlite3.Connection) -> set[str]:
    """取出库内全部用户表名。

    功能：用于断言「哪些表建出来了」「失败后哪些表不该存在」。
    参数：
        conn: 目标连接。
    返回：表名集合（字符串）。
    异常：无。
    副作用：无，只读 sqlite_master。
    """
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row["name"] for row in rows}


def test_first_run_returns_all_migration_file_names() -> None:
    """首次执行必须返回本次实际执行的脚本名，顺序按文件名。

    功能：返回值是「这次做了什么」的唯一凭据，`init` 输出与人工验收都依赖它。
    参数：无。
    返回：无。
    异常：返回值不是四个脚本名时断言失败。
    副作用：在内存库建表。
    """
    conn = _connect_memory()
    applied = apply_migrations(conn, REAL_MIGRATIONS_DIR)

    expected = sorted(path.name for path in REAL_MIGRATIONS_DIR.glob("*.sql"))
    assert applied == expected, f"首次执行返回 {applied}，期望 {expected}"


def test_first_run_creates_every_business_table() -> None:
    """首次执行必须建出七张业务表，一张都不许少。

    功能：逐表断言而不是只数个数——表名写错与漏建在 `tables=N` 上可能数值相同。
    参数：无。
    返回：无。
    异常：任一张表缺失时断言失败并点名。
    副作用：在内存库建表。
    """
    conn = _connect_memory()
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    tables = _table_names(conn)

    missing = [name for name in BUSINESS_TABLES if name not in tables]
    assert not missing, f"迁移后缺少业务表：{missing}；实际表={sorted(tables)}"


def test_second_run_returns_empty_list() -> None:
    """第二次执行必须返回空列表——已登记的版本一律跳过。

    功能：
        这是幂等的核心判据：第二次跑不能有任何「又执行了一遍」的迹象。
        返回空列表而不是静默 None，是为了让人能从返回值直接看出「本轮无事可做」。

    参数：无。
    返回：无。
    异常：返回非空列表时断言失败，并列出被重复执行的脚本。
    副作用：在内存库重复执行迁移（应全部跳过）。
    """
    conn = _connect_memory()
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    second = apply_migrations(conn, REAL_MIGRATIONS_DIR)

    assert second == [], f"第二次执行返回 {second}，期望空列表（全部应跳过）"


def test_second_run_does_not_change_table_count() -> None:
    """第二次执行后表数必须不变。

    功能：
        表数变化说明有脚本绕过登记被重复执行（例如 CREATE TABLE 不带 IF NOT EXISTS 时报错、
        带 IF NOT EXISTS 时静默重建），两种都不该发生。

    参数：无。
    返回：无。
    异常：表数变化时断言失败。
    副作用：在内存库重复执行迁移。
    """
    conn = _connect_memory()
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    first_count = count_user_tables(conn)
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    second_count = count_user_tables(conn)

    assert first_count == second_count, (
        f"重复执行后表数从 {first_count} 变成 {second_count}"
    )


def test_second_run_does_not_duplicate_schema_version_rows() -> None:
    """schema_version 每个版本只能有一行，主键约束不许被绕过。

    功能：
        登记行重复会让「已执行过」的判断失去意义，也会让后续迁移的版本比对错乱。
        断言「行数 == 脚本数」而不是「行数 > 0」，才能抓住重复登记。

    参数：无。
    返回：无。
    异常：行数与脚本数不等时断言失败。
    副作用：在内存库重复执行迁移。
    """
    conn = _connect_memory()
    apply_migrations(conn, REAL_MIGRATIONS_DIR)
    apply_migrations(conn, REAL_MIGRATIONS_DIR)

    row = conn.execute(f"SELECT count(*) AS n FROM {SCHEMA_VERSION_TABLE}").fetchone()
    expected = len(list(REAL_MIGRATIONS_DIR.glob("*.sql")))

    assert row["n"] == expected, (
        f"{SCHEMA_VERSION_TABLE} 有 {row['n']} 行，期望 {expected} 行（每个脚本一行）"
    )


def test_broken_migration_raises_migration_error_with_file_name() -> None:
    """半途失败的迁移必须抛 MigrationError，且消息里带文件名。

    功能：
        消息不带文件名时，上层只能看到一个裸 SQLite 错误，无法定位是哪个迁移挂了。

    参数：无。
    返回：无。
    异常：未抛 MigrationError 或消息缺文件名时断言失败。
    副作用：在内存库尝试执行失败迁移（应整体回滚）。
    """
    conn = _connect_memory()
    broken_file = next(iter(sorted(BROKEN_MIGRATIONS_DIR.glob("*.sql"))))

    with pytest.raises(MigrationError) as excinfo:
        apply_migrations(conn, BROKEN_MIGRATIONS_DIR)

    message = str(excinfo.value)
    assert broken_file.name in message, (
        f"MigrationError 消息里必须带文件名 {broken_file.name!r}，实际：{message}"
    )


def test_broken_migration_rolls_back_the_created_table() -> None:
    """半途失败时，同一个文件里先建好的表必须一并回滚。

    功能：
        这是规范 3.1-2 的核心：整文件一个事务。若先建的 probe_half 残留，
        说明执行器把文件拆成了多个事务，历史上一旦发生就会留下半套表且无人察觉。

    参数：无。
    返回：无。
    异常：probe_half 残留时断言失败。
    副作用：在内存库尝试执行失败迁移。
    """
    conn = _connect_memory()

    with pytest.raises(MigrationError):
        apply_migrations(conn, BROKEN_MIGRATIONS_DIR)

    tables = _table_names(conn)
    assert "probe_half" not in tables, (
        f"失败迁移留下的半成品表 probe_half 仍在库内；实际表={sorted(tables)}"
    )


def test_broken_migration_leaves_no_schema_version_row() -> None:
    """半途失败时不得在 schema_version 留下该版本登记行。

    功能：
        登记行若被写入，下次执行会认为「已迁移过」而直接跳过，这个版本就永远缺失了——
        这是最难排查的一类脏库，必须钉死。

    参数：无。
    返回：无。
    异常：登记表里出现失败版本时断言失败。
    副作用：在内存库尝试执行失败迁移。
    """
    conn = _connect_memory()
    broken_file = next(iter(sorted(BROKEN_MIGRATIONS_DIR.glob("*.sql"))))
    version = int(broken_file.name.split("_", 1)[0])

    with pytest.raises(MigrationError):
        apply_migrations(conn, BROKEN_MIGRATIONS_DIR)

    row = conn.execute(
        f"SELECT count(*) AS n FROM {SCHEMA_VERSION_TABLE} WHERE version = ?",
        (version,),
    ).fetchone()
    assert row["n"] == 0, f"失败迁移的版本 {version} 被登记进了 {SCHEMA_VERSION_TABLE}"


def test_single_script_success_registers_version() -> None:
    """单个合法脚本执行成功后必须登记版本并建出表。

    功能：
        与失败样本构成对照：同样走「逐条拆分 + 单事务」路径，成功时表与登记行都要在，
        失败时两者都要不在。只有成对验证，才能证明回滚来自事务边界而不是脚本本身没执行。

    参数：无。
    返回：无。
    异常：表未建出或登记行缺失时断言失败。
    副作用：在内存库建表。
    """
    conn = _connect_memory()
    applied = apply_migrations(conn, OK_MIGRATIONS_DIR)

    assert applied == ["001_正常迁移.sql"], f"应执行一个脚本，实际 {applied}"
    assert "probe_ok" in _table_names(conn), "正常脚本应建出 probe_ok 表"
    row = conn.execute(
        f"SELECT count(*) AS n FROM {SCHEMA_VERSION_TABLE} WHERE version = 1"
    ).fetchone()
    assert row["n"] == 1, "正常脚本必须登记 version=1"


def test_missing_migrations_directory_raises_migration_error() -> None:
    """迁移目录不存在必须抛 MigrationError，且消息带路径。

    功能：目录写错（尤其在 cwd 与仓库根不一致时）是高频事故，静默返回空列表会让
          `init` 打出 `tables=1` 却没人知道只建了 schema_version。
    参数：无。
    返回：无。
    异常：未抛 MigrationError 时断言失败。
    副作用：无。
    """
    conn = _connect_memory()

    with pytest.raises(MigrationError) as excinfo:
        apply_migrations(conn, PROJECT_ROOT / "tests" / "__not_a_directory__")

    assert "迁移脚本目录不存在" in str(excinfo.value), (
        f"消息应明说目录不存在，实际：{excinfo.value}"
    )


def test_migration_without_numeric_prefix_raises_migration_error() -> None:
    """文件名缺少数字序号前缀必须抛 MigrationError，不许当成 version=0 混进去。

    功能：
        版本号取自文件名前缀。前缀缺失时若按 0 处理，该脚本会占掉 version=0，
        后续所有版本比对都会错位；若静默跳过，脚本内容则永远不执行。两种都必须拒绝。

    参数：无。
    返回：无。
    异常：未抛 MigrationError 或消息不含文件名时断言失败。
    副作用：无（失败在建表之前）。
    """
    conn = _connect_memory()
    no_prefix_file = next(iter(sorted(NOPREFIX_MIGRATIONS_DIR.glob("*.sql"))))

    with pytest.raises(MigrationError) as excinfo:
        apply_migrations(conn, NOPREFIX_MIGRATIONS_DIR)

    message = str(excinfo.value)
    assert "数字序号前缀" in message, f"消息应说明缺少数字序号前缀，实际：{message}"
    assert no_prefix_file.name in message, (
        f"消息应带文件名 {no_prefix_file.name!r}，实际：{message}"
    )


def test_directory_without_sql_returns_empty_list() -> None:
    """目录存在但没有 .sql 时返回空列表，不许抛异常。

    功能：迁移目录随功能演进可能暂时为空，此时应「无事可做」而不是「失败」。
    参数：无。
    返回：无。
    异常：抛异常或返回非空列表时断言失败。
    副作用：无。
    """
    conn = _connect_memory()
    applied = apply_migrations(conn, PROJECT_ROOT / "tools")

    assert applied == [], f"不含 .sql 的目录应返回空列表，实际返回 {applied}"
