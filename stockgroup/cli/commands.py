"""子命令处理函数：每个 `cmd_*` 对应契约里的一条命令。

功能：
    集中放 11 个子命令的处理函数。本批只落地两条真命令
    （`init` 建库建表、`account init` 建三账户），其余九条的处理函数已经就位、
    函数体抛 `NotImplementedError`，下一批逐条填实现——这样参数校验（含日期
    格式）与退出码映射现在就能生效，不必等业务代码写完。

    两条真命令都不写死判据数字：`tables=N` 由 `data.db.count_user_tables()`
    从 `sqlite_master` 数出来，`schema_version=N` 由登记表 `max(version)` 给出。

参数：
    各函数收一个 `argparse.Namespace`，字段名与 `parser.py` 注册的一致。

返回：
    各函数返回进程退出码。

异常：
    各函数抛项目异常（`UsageError` / `GateFailure` / `DataMissingError` /
    `MigrationError`），由 `cli.main()` 统一翻成退出码，本模块不与 `sys.exit` 打交道。

副作用：
    `init` 与 `account init` 写库文件；其余子命令暂无副作用。

依据：`contracts/cli-contracts.md` 第 0 节 `init`、第 0b 节 `account init`。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from stockgroup import config
from stockgroup.cli.parser import SUBCOMMAND_PURPOSE
from stockgroup.cli.schema import (
    _current_schema_version,
    _display_path,
    _expected_table_columns,
    _verify_schema,
)
from stockgroup.data import db
from stockgroup.errors import DataMissingError, GateFailure, UsageError


def cmd_init(args: argparse.Namespace) -> int:
    """`init`：按序执行迁移脚本，建库建表并校验结构。

    功能：
        迁移目录缺失或没有任何 `.sql` 时退 3（数据没到）；脚本执行失败或既有表
        结构不符时退 2（数据在但不对）；其余情况退 0。输出区分首次与幂等：
        首次带 `tables=N`，重复执行带 `(existing, verified)`。

    参数：
        args: 含 `db` 的命名空间。

    返回：
        进程退出码，成功恒为 0。

    异常：
        `DataMissingError`: 迁移目录不存在或为空。
        `db.MigrationError`: 脚本执行失败或结构不符。

    副作用：
        创建库文件、建表、写 `schema_version` 登记行。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    migrations_dir = config.MIGRATIONS_DIR
    if not migrations_dir.is_dir():
        raise DataMissingError(f"迁移脚本目录不存在：{migrations_dir}")
    if not any(migrations_dir.glob("*.sql")):
        raise DataMissingError(f"迁移脚本目录为空：{migrations_dir}")

    conn = db.connect(db_path)
    try:
        applied = db.apply_migrations(conn, migrations_dir)
        _verify_schema(conn, _expected_table_columns(migrations_dir))
        tables = db.count_user_tables(conn)
        version = _current_schema_version(conn)
    finally:
        conn.close()

    label = _display_path(db_path)
    if applied:
        print(f"init db={label} schema_version={version} tables={tables}")
    else:
        print(f"init db={label} schema_version={version} (existing, verified)")
    return 0


def cmd_account_init(args: argparse.Namespace) -> int:
    """`account init`：建三个账户，本金各 20 万元。

    功能：
        向 `account` 插入 `rightlong` / `leftlong` / `right` 三行，
        `principal_cents` 与 `cash_cents` 均为 `20000000`（整数分，禁浮点）。
        已存在的账户按 id 跳过，因此重复执行输出 `created=0` 且退出码仍为 0，
        不会产生第二套账户。

    参数：
        args: 含 `db` 与 `as_of`（已由 `parse_date` 归一化的日期）的命名空间。

    返回：
        进程退出码，成功恒为 0。

    异常：
        `DataMissingError`: 库文件不存在（未跑过 `init`）。
        `GateFailure`: 库在但 `account` 表不存在。

    副作用：
        向 `account` 表插入 1~3 行。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(f"数据库文件不存在：{_display_path(db_path)}，请先执行 init")

    conn = db.connect(db_path)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'account'"
        ).fetchone()
        if exists is None:
            raise GateFailure("account 表不存在，请先执行 init")
        # 建账时刻取该日 00:00:00 UTC；时间统一存 'YYYY-MM-DD HH:MM:SS' 文本
        created_at = f"{args.as_of.isoformat()} 00:00:00"
        created = 0
        with db.transaction(conn) as tx:
            for account_id in config.ACCOUNT_IDS:
                cursor = tx.execute(
                    "INSERT OR IGNORE INTO account "
                    "(id, trader, principal_cents, cash_cents, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        account_id,
                        config.ACCOUNT_TRADER_NAMES[account_id],
                        config.PRINCIPAL_CENTS,
                        config.PRINCIPAL_CENTS,
                        created_at,
                        created_at,
                    ),
                )
                created += int(cursor.rowcount)
    finally:
        conn.close()

    principal_yuan = config.PRINCIPAL_CENTS // 100
    ids_text = ", ".join(config.ACCOUNT_IDS)
    print(
        f"account init date={args.as_of.isoformat()} created={created} "
        f"({ids_text}) principal={principal_yuan}"
    )
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    """`ingest`：把 CSV 灌入 SQLite（本批未实现）。

    功能：
        先做参数互斥校验：日期参数与 `--all` 只能给一个，也必须给一个。
        校验放在抛 `NotImplementedError` 之前，这样 `ingest 2026-12-04 --all`
        现在就能得到退出码 1，而不是被「尚未实现」盖掉。

    参数：
        args: 含 `as_of`、`all_dates`、`full` 的命名空间。

    返回：
        退出码（本批不会正常返回）。

    异常：
        `UsageError`: 日期与 `--all` 同时给出，或两者都没给。
        `NotImplementedError`: 本批尚未实现业务。

    副作用：无。
    """
    if args.all_dates and args.as_of is not None:
        raise UsageError("ingest 的日期参数与 --all 互斥，二者只能给一个")
    if not args.all_dates and args.as_of is None:
        raise UsageError("ingest 必须给日期参数，或使用 --all 做全量迁移")
    raise NotImplementedError(SUBCOMMAND_PURPOSE["ingest"])


def cmd_ingest_hub(args: argparse.Namespace) -> int:
    """`ingest-hub`：批量灌入派生层历史（本批未实现）。

    功能：占位，参数解析已就位。
    参数：
        args: 含 `date_from`、`date_to`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["ingest-hub"])


def cmd_check(args: argparse.Namespace) -> int:
    """`check`：跑十项数据门禁（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `as_of`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["check"])


def cmd_trader(args: argparse.Namespace) -> int:
    """`trader`：单个交易员跑一次决策（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `trader_id`、`as_of`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["trader"])


def cmd_screen(args: argparse.Namespace) -> int:
    """`screen`：股票筛选与十判据分档（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `as_of`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["screen"])


def cmd_report(args: argparse.Namespace) -> int:
    """`report`：生成四份产物（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `as_of`、`send_mail`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["report"])


def cmd_run(args: argparse.Namespace) -> int:
    """`run`：一条命令跑完整个流水线（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `as_of`、`send_mail`、`force`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["run"])


def cmd_caliber_diff(args: argparse.Namespace) -> int:
    """`caliber-diff`：比对两个交易日的口径（本批未实现）。

    功能：占位，参数解析与日期校验已就位。
    参数：
        args: 含 `date_left`、`date_right`、`db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["caliber-diff"])


def cmd_bench(args: argparse.Namespace) -> int:
    """`bench`：性能基准与数据水位（本批未实现）。

    功能：占位，参数解析已就位。
    参数：
        args: 含 `db` 的命名空间。
    返回：退出码（本批不会正常返回）。
    异常：
        `NotImplementedError`: 始终抛出。
    副作用：无。
    """
    raise NotImplementedError(SUBCOMMAND_PURPOSE["bench"])
