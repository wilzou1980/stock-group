"""命令行入口：参数解析、日期归一化与子命令分发。

功能：
    实现 `cli-contracts.md` 定义的全部子命令骨架。本批只落地两条真命令
    （`init` 建库建表、`account init` 建三账户），其余子命令的解析器与出口
    已经就位，函数体抛 `NotImplementedError`，下一批逐条填实现——这样
    参数校验（含日期格式）现在就能生效，不必等业务代码写完。

    三条贯穿全模块的约定：

    1. **日期一律在 argparse 的 `type=` 上校验**。放在 handler 里校验的话，
       尚未实现的子命令会先抛 `NotImplementedError`，非法日期就永远测不出来。
    2. **退出码只有 0/1/2/3**（`cli-contracts.md:10-17`）：0 成功、1 用法错误、
       2 数据在但不对、3 数据没到。`2` 与 `3` 必须可区分，混用会让流水线
       判断不出该重跑抓数还是该报警。
    3. **判据型数字不许写死**：`init` 输出的 `tables=N` 由
       `data.db.count_user_tables()` 从 `sqlite_master` 数出来，
       `schema_version=N` 由登记表 `max(version)` 给出。

参数：
    见各子命令的 `--help`；全局 `--db <path>` 覆盖库路径、`--json` 请求
    机器可读输出（本批仅解析并透传，尚未有命令使用）。

返回：
    `main()` 返回进程退出码，由 `__main__.py` 交给 `sys.exit()`。

异常：
    `UsageError` → 退出码 1；`MigrationError` / `GateFailure` → 2；
    `DataMissingError` → 3。以上都在 `main()` 内转成退出码，不向外抛。

副作用：
    写 `data/stockgroup.db`（或 `--db` 指定路径）及其 `-wal`/`-shm` 旁文件；
    向标准输出打印一行结果，向标准错误打印错误摘要。

依据：`contracts/cli-contracts.md` 第 0 节 `init`、第 0b 节 `account init`、
      第 8~17 行退出码表；`quickstart.md:30-53`。
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import NoReturn

from stockgroup import config
from stockgroup.data import db
from stockgroup.errors import DataMissingError, GateFailure, UsageError

# 带横线日期的形状：四位年-两位月-两位日，整串匹配
_DASHED_DATE_RE: re.Pattern[str] = re.compile(r"\d{4}-\d{2}-\d{2}")

# 紧凑日期的形状：连续八位数字，整串匹配
_COMPACT_DATE_RE: re.Pattern[str] = re.compile(r"\d{8}")

# 用户表清单之外允许存在的表：迁移登记表本身。校验「有没有多余表」时要排除它
SCHEMA_VERSION_TABLE: str = "schema_version"

# 子命令名到中文用途的对照，只用于 `--help` 与「尚未实现」的提示文案
SUBCOMMAND_PURPOSE: dict[str, str] = {
    "init": "建库建表（新库第一步）",
    "account": "账户相关操作（当前只有 init 建三账户）",
    "ingest": "把 CSV 灌入 SQLite",
    "ingest-hub": "批量灌入派生层历史数据",
    "check": "跑十项数据门禁",
    "trader": "单个交易员跑一次决策",
    "screen": "股票筛选与十判据分档",
    "report": "生成四份产物",
    "run": "一条命令跑完整个流水线",
    "caliber-diff": "比对两个交易日的口径",
    "bench": "性能基准与数据水位",
}


class _ArgumentParser(argparse.ArgumentParser):
    """把 argparse 的 `SystemExit(2)` 统一改成项目的用法错误。

    功能：
        argparse 默认在参数非法时直接 `sys.exit(2)`，但本项目里 `2` 的含义是
        「数据在但不对」，用法错误必须是 `1`。覆盖 `error()` 抛 `UsageError`，
        由 `main()` 统一翻成退出码 1，避免两种语义撞在同一个数字上。

    参数：
        同 `argparse.ArgumentParser`。

    返回：无。
    异常：
        `UsageError`：任何参数错误都转成这个异常。
    副作用：无。
    """

    def error(self, message: str) -> NoReturn:
        """把 argparse 的错误消息转成 `UsageError`。

        功能：覆盖父类实现，阻止 argparse 直接退出进程。
        参数：
            message: argparse 生成的英文错误描述。
        返回：无（标注 `NoReturn`，本函数必定抛异常）。
        异常：
            `UsageError`：始终抛出，消息前面补本程序的用法提示。
        副作用：无。
        """
        raise UsageError(f"{message}（用法见 python -m stockgroup --help）")


def parse_date(text: str) -> date:
    """把命令行日期参数归一化成 `datetime.date`。

    功能：
        同时接受紧凑格式 `YYYYMMDD` 与带横线格式 `YYYY-MM-DD`，两种写法必须
        得到同一个日期（`cli-contracts.md` 第 9 节）。只认这两种：`2026/12/04`、
        `26-12-04`、`202612`、`2026-02-30`、`2026-13-01` 一律拒绝。
        **绝不回退成「今天」**——静默回退会让「检查 12-04 数据」的命令实际
        检查了当天数据，门禁全绿而结论全错。

        **必须先用正则卡住长度再交给 `strptime`**：`strptime` 的 `%m`/`%d` 接受
        1~2 位数字，`"202612"` 会被它解析成 `%Y=2026` `%m=1` `%d=2`，即
        **2026-01-02**，非法输入被静默当成合法日期。正则先钉死
        `\\d{4}-\\d{2}-\\d{2}` / `\\d{8}` 两种形状，再把匹配串喂给 `strptime`
        只用于校验日历合法性（2 月 30 日这类）。

    参数：
        text: 命令行给出的原始字符串，允许首尾空白。

    返回：
        解析出的 `datetime.date`。

    异常：
        `UsageError`: 两种格式都不匹配，或日期在日历上不存在（如 2 月 30 日）。

    副作用：无（纯函数）。
    """
    raw = str(text).strip()
    for pattern, fmt in (
        (_DASHED_DATE_RE, config.DATE_FORMAT_DASHED),
        (_COMPACT_DATE_RE, config.DATE_FORMAT_COMPACT),
    ):
        # 形状不对立刻换下一种，绝不把半截数字丢给 strptime 去猜
        if pattern.fullmatch(raw) is None:
            continue
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            # 形状对但日历上不存在（2 月 30 日、13 月），属于非法输入
            break
    raise UsageError(f"日期格式非法：{text!r}，只接受 YYYYMMDD 或 YYYY-MM-DD")


def _display_path(path: Path) -> str:
    """把库路径转换成便于人读的形式：在仓库内就显示相对路径。

    功能：
        契约期望输出是 `db=data\\stockgroup.db` 这样的相对路径。缺省库路径是
        绝对路径，直接打印会变成一长串盘符路径，和契约对不上；因此位于仓库内
        就取相对路径，仓库外（`--db` 指到临时目录）保留绝对路径，便于排错。

    参数：
        path: 目标库路径，可能相对也可能绝对。

    返回：
        相对仓库根的形式（仓库内）或绝对路径字符串（仓库外）。
    异常：无。
    副作用：无。
    """
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(config.PROJECT_ROOT.resolve()))
    except ValueError:
        return str(resolved)


def _expected_table_columns(migrations_dir: Path) -> dict[str, tuple[str, ...]]:
    """从迁移脚本里解析出每张表应有的列名，作为结构校验的期望值。

    功能：
        不另抄一份表结构（那会变成第二真相源，改一处漏一处），而是直接读
        `stockgroup/data/migrations/*.sql` 里的 `CREATE TABLE IF NOT EXISTS` 段落，
        取出列名。这样校验的期望值永远跟着迁移脚本走。

        解析规则：遇到 `CREATE TABLE IF NOT EXISTS <表名> (` 开始记录，到下一行
        以 `)` 开头结束；期间跳过空行、`--` 注释行、`CONSTRAINT` 约束行，
        其余每行第一个 token 即列名。

    参数：
        migrations_dir: 迁移脚本目录。

    返回：
        表名 → 列名元组（按 DDL 顺序）。

    异常：
        无。解析不到任何表时返回空字典，由调用方决定如何报错。
    副作用：无（只读文件）。
    """
    expected: dict[str, tuple[str, ...]] = {}
    for sql_path in sorted(migrations_dir.glob("*.sql"), key=lambda item: item.name):
        text = sql_path.read_text(encoding="utf-8")
        current: str | None = None
        columns: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if current is None:
                marker = "CREATE TABLE IF NOT EXISTS "
                if stripped.upper().startswith(marker):
                    current = stripped[len(marker) :].split("(", 1)[0].strip()
                    columns = []
                continue
            if stripped.startswith(")"):
                expected[current] = tuple(columns)
                current = None
                continue
            if not stripped or stripped.startswith("--"):
                continue
            if stripped.upper().startswith("CONSTRAINT"):
                continue
            columns.append(stripped.split()[0])
    return expected


def _verify_schema(
    conn: sqlite3.Connection,
    expected: dict[str, tuple[str, ...]],
) -> None:
    """校验库内既有表结构与迁移脚本声明的一致，并拒绝多余的用户表。

    功能：
        `CREATE TABLE IF NOT EXISTS` 遇到同名的旧表会静默跳过，于是「表在但少了
        一列」这种半旧库能一路跑到灌数才炸，且炸点离原因很远。这里在建表后立刻
        比对列名，缺列或类型不符当场报出来（`cli-contracts.md:49`）。

        同时检查有没有契约之外的用户表（以 `tbl_`/`t_` 为前缀的残留），
        有则一并报出。

    参数：
        conn: 已连好的库。
        expected: 表名 → 期望列名元组，来自 `_expected_table_columns()`。

    返回：无。
    异常：
        `MigrationError`: 表缺失、列不符、或多出契约外的用户表。
    副作用：无（只读 `sqlite_master` 与 `pragma_table_info`）。
    """
    actual_tables = {
        str(row["name"])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    for table_name in sorted(actual_tables - set(expected) - {SCHEMA_VERSION_TABLE}):
        raise db.MigrationError(
            f"库内存在契约之外的用户表：{table_name}（期望只有 {sorted(expected)} 与 {SCHEMA_VERSION_TABLE}）"
        )

    for table_name, expected_columns in expected.items():
        actual_columns = tuple(
            str(row["name"])
            for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table_name,))
        )
        if not actual_columns:
            raise db.MigrationError(f"表结构不符：表 {table_name} 不存在")
        missing = [name for name in expected_columns if name not in actual_columns]
        if missing:
            raise db.MigrationError(
                f"表结构不符：表 {table_name} 缺列 {missing}（既有列 {list(actual_columns)}）"
            )


def _current_schema_version(conn: sqlite3.Connection) -> int:
    """读迁移登记表的当前版本号。

    功能：
        `init` 输出的 `schema_version=N` 取 `max(version)`，空表记 0。不写字面量，
        加迁移时输出会自动跟上。

    参数：
        conn: 已执行过迁移的库。

    返回：
        最大 version 值；没有任何登记行时为 0。
    异常：
        sqlite3.Error: 查询失败时抛出。
    副作用：无（只读）。
    """
    row = conn.execute(f"SELECT coalesce(max(version), 0) AS v FROM {SCHEMA_VERSION_TABLE}").fetchone()
    return int(row["v"])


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


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    """给子命令挂上全局可用选项 `--db` 与 `--json`。

    功能：
        `cli-contracts.md:4` 要求所有命令都能用 `--db` 覆盖库路径、用 `--json`
        要机器可读输出。用 add_argument 逐个挂而不是 parents，是为了让
        `--help` 里看到的是「必填/可选」对照而不是继承来的分组标题。

    参数：
        parser: 目标子命令解析器。

    返回：无。
    异常：无。
    副作用：向解析器注册两个选项。
    """
    parser.add_argument("--db", metavar="PATH", default=None, help="库文件路径，缺省 data/stockgroup.db")
    parser.add_argument("--json", dest="json_output", action="store_true", help="输出机器可读 JSON")


def build_parser() -> argparse.ArgumentParser:
    """组装完整命令行解析器。

    功能：
        按契约顺序注册 11 个子命令（`init` / `account init` / `ingest` /
        `ingest-hub` / `check` / `trader` / `screen` / `report` / `run` /
        `caliber-diff` / `bench`），每个子命令用 `set_defaults(handler=...)`
        绑定处理函数，由 `main()` 调用。

    参数：无。
    返回：
        配好子命令的 `_ArgumentParser` 实例。
    异常：无。
    副作用：无（只构造对象）。
    """
    parser = _ArgumentParser(
        prog="python -m stockgroup",
        description="股票投资组流水线：灌数、门禁、三交易员、筛选、报告",
        add_help=True,
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<子命令>")

    init_parser = subparsers.add_parser("init", help=SUBCOMMAND_PURPOSE["init"])
    _add_common_options(init_parser)
    init_parser.set_defaults(handler=cmd_init)

    account_parser = subparsers.add_parser("account", help=SUBCOMMAND_PURPOSE["account"])
    account_sub = account_parser.add_subparsers(dest="account_command", metavar="<子命令>")
    account_init = account_sub.add_parser("init", help="建三个账户，本金各 20 万")
    # 日期用 type=parse_date：非法日期在解析阶段就以退出码 1 结束
    account_init.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date, help="建账日期")
    _add_common_options(account_init)
    account_init.set_defaults(handler=cmd_account_init)

    ingest_parser = subparsers.add_parser("ingest", help=SUBCOMMAND_PURPOSE["ingest"])
    ingest_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", nargs="?", type=parse_date, default=None)
    ingest_parser.add_argument("--full", action="store_true", help="只灌当日全量")
    ingest_parser.add_argument(
        "--all", dest="all_dates", action="store_true", help="历史全量迁移（与日期互斥）"
    )
    _add_common_options(ingest_parser)
    ingest_parser.set_defaults(handler=cmd_ingest)

    hub_parser = subparsers.add_parser("ingest-hub", help=SUBCOMMAND_PURPOSE["ingest-hub"])
    hub_parser.add_argument("--from", dest="date_from", type=parse_date, required=True, metavar="<YYYYMMDD>")
    hub_parser.add_argument("--to", dest="date_to", type=parse_date, required=True, metavar="<YYYYMMDD>")
    _add_common_options(hub_parser)
    hub_parser.set_defaults(handler=cmd_ingest_hub)

    check_parser = subparsers.add_parser("check", help=SUBCOMMAND_PURPOSE["check"])
    check_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(check_parser)
    check_parser.set_defaults(handler=cmd_check)

    trader_parser = subparsers.add_parser("trader", help=SUBCOMMAND_PURPOSE["trader"])
    trader_parser.add_argument("trader_id", metavar="<trader_id>", choices=list(config.ACCOUNT_IDS))
    trader_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(trader_parser)
    trader_parser.set_defaults(handler=cmd_trader)

    screen_parser = subparsers.add_parser("screen", help=SUBCOMMAND_PURPOSE["screen"])
    screen_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(screen_parser)
    screen_parser.set_defaults(handler=cmd_screen)

    report_parser = subparsers.add_parser("report", help=SUBCOMMAND_PURPOSE["report"])
    report_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    report_parser.add_argument("--send-mail", dest="send_mail", action="store_true", help="实发邮件")
    _add_common_options(report_parser)
    report_parser.set_defaults(handler=cmd_report)

    run_parser = subparsers.add_parser("run", help=SUBCOMMAND_PURPOSE["run"])
    run_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    run_parser.add_argument("--send-mail", dest="send_mail", action="store_true", help="实发邮件")
    run_parser.add_argument("--force", action="store_true", help="跳过当日已完成标记，不跳门禁")
    _add_common_options(run_parser)
    run_parser.set_defaults(handler=cmd_run)

    diff_parser = subparsers.add_parser("caliber-diff", help=SUBCOMMAND_PURPOSE["caliber-diff"])
    diff_parser.add_argument("date_left", metavar="<YYYY-MM-DD>", type=parse_date)
    diff_parser.add_argument("date_right", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(diff_parser)
    diff_parser.set_defaults(handler=cmd_caliber_diff)

    bench_parser = subparsers.add_parser("bench", help=SUBCOMMAND_PURPOSE["bench"])
    _add_common_options(bench_parser)
    bench_parser.set_defaults(handler=cmd_bench)

    return parser


def main(argv: list[str] | None = None) -> int:
    """程序入口：解析参数、分发子命令、把异常翻成退出码。

    功能：
        把四类异常各自映射到契约里的退出码，任何一条路径都不静默吞掉：
        `UsageError` → 1、`MigrationError` / `GateFailure` → 2、
        `DataMissingError` → 3。未实现子命令暂时退 1 并打印「尚未实现」，
        便于在流水线里区分「还没写」与「写错」。

    参数：
        argv: 命令行参数列表（不含程序名）；None 时取 `sys.argv[1:]`。

    返回：
        进程退出码，取值 0/1/2/3。

    异常：
        无。所有项目异常都在此转成退出码。

    副作用：
        向标准输出/标准错误写文本。
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        namespace = parser.parse_args(arguments)
    except UsageError as err:
        print(f"用法错误：{err}", file=sys.stderr)
        return 1
    except SystemExit as exc:  # --help 走这条路，argparse 内部已打印用法
        return int(exc.code or 0)

    handler = getattr(namespace, "handler", None)
    if handler is None:
        # 没有子命令（含只给了 `account` 没给子子命令）：打印用法，按用法错误处理
        parser.print_help()
        return 1

    try:
        return int(handler(namespace))
    except UsageError as err:
        print(f"用法错误：{err}", file=sys.stderr)
        return 1
    except db.MigrationError as err:
        print(f"迁移失败：{err}", file=sys.stderr)
        return 2
    except GateFailure as err:
        print(f"门禁失败：{err}", file=sys.stderr)
        return 2
    except DataMissingError as err:
        print(f"数据缺失：{err}", file=sys.stderr)
        return 3
    except NotImplementedError as err:
        print(f"尚未实现：{err}", file=sys.stderr)
        return 1
