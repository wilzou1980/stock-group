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
import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli.parser import SUBCOMMAND_PURPOSE
from stockgroup.cli.schema import (
    _current_schema_version,
    _display_path,
    _expected_table_columns,
    _verify_schema,
)
from stockgroup.data import csvio, db, fetch, store
from stockgroup.errors import DataMissingError, GateFailure, UsageError

# 本机固定时区偏移，用于 `--json` 的 ISO 8601 时间戳（契约 D.4 要求带 `+08:00`）。
# 不读系统时区、不用 `time.strftime("%z")`：后者在 Windows 下常返回空串，
# 拼出来的时间戳会缺偏移，下游按 ISO 解析会直接失败
_LOCAL_UTC_OFFSET: str = "+08:00"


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
    """`ingest`：把 `trade_data` 的 K 线 CSV 灌入 SQLite 的 `bar` 表。

    功能：
        三种模式，参数互斥校验放在最前，保证 `ingest <date> --all` 在任何读库
        动作之前就以退出码 1 结束：
        - `--all`：扫 `daily/` + `etf/` + `index/` 全部文件，`kind` 取目录名；
        - 默认（给日期）：增量 UPSERT，只写该日及之后的行；
        - `--full`（给日期）：删该日及之后的行再重灌，用于该日数据重建。
          **删除与重灌在 `store` 内同一个事务里完成**，坏表头时一并回滚，不会
          出现「删掉了没补上」的数据缺口。
        文件数与行数一律现场数出来，不写死 4617 / 2906532——写死会让验收数字
        永远「通过」而实际已偏离（规范 §3.6 判据型数字不许写死）。

    参数：
        args: 含 `as_of`（已归一化的 date 或 None）、`all_dates`、`full`、`db`。

    返回：
        进程退出码：0 成功；2 有坏行（解析失败）被跳过；3 源目录缺失、文件数为 0，
        或目标库尚未初始化（`bar` 表不存在）。

    异常：
        `UsageError`: 日期与 `--all` 同时给出、两者都没给，或 `--all` 与 `--full`
            同时给出。
        `DataMissingError`: 源目录不存在、一个 K 线文件都没找到，或目标库缺 `bar` 表。
        `GateFailure`: 有坏行时由主流程按退出码 2 处理（此处不抛，改为返回 2）。

    副作用：
        写 `bar` 表；产生 `-wal`/`-shm` 旁文件；向标准输出打印两行汇总。
    """
    if args.all_dates and args.as_of is not None:
        raise UsageError("ingest 的日期参数与 --all 互斥，二者只能给一个")
    if not args.all_dates and args.as_of is None:
        raise UsageError("ingest 必须给日期参数，或使用 --all 做全量迁移")
    if args.all_dates and args.full:
        # --all 本身就是全量重建，--full 只在指定日期时有「删该日及之后」的意义；
        # 两者同时给说明用户意图有歧义，静默丢掉 --full 会让人误以为已按预期重建
        raise UsageError(
            "ingest 的 --all 与 --full 不能组合：--all 已是从零全量重建，"
            "--full 只在指定日期时才有「删该日及之后重灌」的意义"
        )

    source_root = config.TRADE_DATA_DIR
    if not source_root.is_dir():
        raise DataMissingError(f"行情源目录不存在：{source_root}")

    db_path = Path(args.db) if args.db else config.DB_PATH
    conn = db.connect(db_path)
    started = time.monotonic()
    try:
        # bar 表由 init 建，不是 ingest 建的：没初始化就直连会崩在
        # "no such table: bar" 上，用户看到 traceback 且与用法错误同退出码 1
        _require_bar_table(conn, db_path)
        if args.all_dates:
            stat = store.ingest_all(conn)
        else:
            since_date = args.as_of.isoformat()
            # --full 的删除交给 store，与灌入同事务（W33 P0：分两个事务会只删不补）
            stat = store.ingest_since(
                conn,
                since_date,
                rebuild_from=since_date if args.full else None,
            )
    finally:
        conn.close()
    elapsed = time.monotonic() - started

    if stat.files == 0:
        raise DataMissingError(f"源目录里没有任何 K 线 CSV：{source_root}")

    if args.all_dates:
        print(
            f"[ingest] full rebuild from {stat.files} files "
            f"(daily {stat.daily_files} / etf {stat.etf_files} / index {stat.index_files})"
        )
    else:
        mode = "rebuild" if args.full else "incremental"
        print(f"[ingest] {mode} since {args.as_of.isoformat()}, from {stat.files} files")
    print(
        f"[ingest] rows={stat.rows} inserted, elapsed={elapsed:.2f}s, "
        f"db={_db_size_mb(db_path):.1f}MB"
    )
    if stat.bad:
        print(f"[ingest] bad={stat.bad} 行解析失败已跳过（退出码 2）", file=sys.stderr)
        return 2
    return 0


def _require_bar_table(conn: sqlite3.Connection, db_path: Path) -> None:
    """确认目标库里已经有 `bar` 表，没有就按「数据缺失」退出。

    功能：
        `bar` 表是 `init` 建的，不是 `ingest` 建的。未初始化就直连灌库会崩在
        `sqlite3.OperationalError: no such table: bar` 上——用户看到的是 traceback，
        而且这个崩溃与用法错误共用退出码 1，脚本无法分辨「参数写错」与「库没建」。
        因此在任何写入之前先查一次表是否存在，缺表就抛 `DataMissingError`（退出码
        3，与「源目录缺失」同类语义），并给出可照抄的修复命令。

        **不删库文件**：文件是 `db.connect()` 刚创建的还是用户已有的、有没有别的
        表，这里不判断也不该判断；擅自删掉一个可能装着别的东西的库，比留下一个
        空库危险得多。空库只是碍眼，误删是不可逆的。

    参数：
        conn: 已连接的库连接。
        db_path: 库文件路径，仅用于错误消息里指名是哪个库。

    返回：无。

    异常：
        `DataMissingError`: `bar` 表不存在。

    副作用：无，只读 `sqlite_master`。
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bar'"
    ).fetchone()
    if row is None:
        raise DataMissingError(
            f"目标库尚未初始化（缺 bar 表）：{db_path}；"
            f"请先执行 python -m stockgroup init --db {db_path}"
        )


def _db_size_mb(db_path: Path) -> float:
    """给出库文件的体积（MB，含 `-wal` 旁文件）。

    功能：
        `-wal` 里可能还压着未 checkpoint 的页，只量主库文件会少算，所以要一并
        累加。文件不存在时按 0 处理，不抛异常——体积只是输出信息，不该让一条
        已经成功的灌库失败。

    参数：
        db_path: 库文件路径。

    返回：
        体积，单位 MB。

    异常：无。

    副作用：无，只读文件元信息。
    """
    total = 0
    for candidate in (db_path, db_path.with_name(db_path.name + "-wal")):
        if candidate.is_file():
            total += candidate.stat().st_size
    return total / (1024 * 1024)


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
    """`trader`：单个交易员跑一次决策（只读，不落库）。

    功能：转调 `cli/trader_run.py::run_trader`；函数体不放本文件，只因本文件已超
        `plan.md` Q-23 的单文件 600 行上限。
    参数：args 含 `trader_id`、`as_of`（date）、`db`、`json_output`。
    返回：进程退出码，成功 0；异常由 `cli.main()` 按类型翻码。
    异常：`DataMissingError`：库或必需表不在；`GateFailure`：账户行缺、等式不平。
    副作用：读库与只读区 CSV，打印结果；不写任何表。
    """
    from stockgroup.cli.trader_run import run_trader
    return run_trader(args)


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


def cmd_collect(args: argparse.Namespace) -> int:
    """`collect`：抓行情层数据，落盘 CSV 并直接写入 `bar` 表。

    功能：
        一条命令跑完「数据收集员每天做的事」：抓全池前复权日K（腾讯）→ 抓当日
        快照（Wind 首发、腾讯兜底）→ 按 `trade_data` 同形落盘 → 直接灌库。
        抓数口径全部照搬原脚本（同码四只加前缀、qfq 640 根、ETF 五只指数六只、
        字段顺序开收高低…），逐条写在 `data/fetch.py` 的模块 docstring 里。

        落盘目录由 `--out` 决定，缺省 `config.COLLECT_OUT_DIR`（本仓库
        `data/collect/`）。P-01 已拍板（2026-12-06）：只写本仓库 `data/` 下，
        由数据收集员从那儿搬；`D:\\AI文档\\BOT` 是只读区，`--out` 指进去一律拒绝。

        `--json` 时标准输出只有一段纯 JSON（可被 `json.loads` 直接解析），
        过程日志一律走标准错误——混在一起会让调用方解析不到。JSON 形态按
        `cli-contracts.md` D.5.3（已定稿）出，成功与失败都是**一行**。

        **失败形态不是靠 `main()` 打中文**：契约 D.5.3 定了五种 `code`，都要带
        `ok:false` + `code` + `message` + `exit_code`。所以本函数自己捕获项目异常，
        翻译成契约形态后再返回退出码——`main()` 那条「打中文到 stderr」的分支
        只能覆盖非 `collect` 命令，覆盖不了这里的机器可读形态。

    参数：
        args: 含 `as_of`（已归一化的 date）、`workers`、`out`、`db`、`json_output`。

    返回：
        进程退出码：0 全部成功；1 用法错误；2 有证券抓取失败、灌库坏行、门禁失败；
        3 数据源不可用（universe 不存在、目标库未初始化）。

    异常：
        无。项目异常都在本函数内翻成契约形态，不向外抛。

    副作用：
        创建 `--out` 目录与 CSV 文件；写 `bar` 表；打印日志与结果。
    """
    try:
        return _collect_impl(args)
    except UsageError as err:
        return _emit_collect_failure(
            args, "usage_error", str(err), 1, extra=None
        )
    except DataMissingError as err:
        return _emit_collect_failure(
            args,
            "data_missing",
            str(err),
            3,
            extra={
                "out_dir": _collect_out_dir(args),
                "db": str(Path(args.db) if args.db else config.DB_PATH),
            },
        )
    except GateFailure as err:
        return _emit_collect_failure(args, "gate_failure", str(err), 2, extra=None)


def _collect_out_dir(args: argparse.Namespace) -> str:
    """给出本次 `collect` 实际使用的落盘目录。

    功能：
        失败形态要回报 `out_dir` 便于定位，但取值逻辑与 `_collect_impl` 必须
        同源，否则错误消息里指的目录与实际写的目录会不一致。抽成一个小函数
        让两处共用一个实现。

    参数：
        args: 含 `out`。

    返回：
        落盘目录的字符串形式。

    异常：无。

    副作用：无。
    """
    return str(Path(args.out) if args.out else config.COLLECT_OUT_DIR)


def _emit_collect_failure(
    args: argparse.Namespace,
    code: str,
    message: str,
    exit_code: int,
    *,
    extra: dict[str, Any] | None,
) -> int:
    """按契约 D.5.3 输出 `collect` 的失败形态并返回退出码。

    功能：
        `--json` 时往**标准输出**写一行 `{"ok": false, "code": ..., "message": ...,
        "exit_code": ...}`（外加该情形该给的额外字段）；文本模式往标准错误写一句
        中文，标准输出留空。两种模式都不重复打第二遍——契约 J-03 要求
        「stdout 只有一行」。

    参数：
        args: 含 `json_output`。
        code: 契约里的失败码，五种之一。
        message: 面向人的错误摘要。
        exit_code: 与 `code` 配对的退出码，必须与返回值一致。
        extra: 该情形额外要给的字段；None 表示不带。

    返回：
        传入的 `exit_code`，供调用方直接 `return`。

    异常：无。

    副作用：向标准输出或标准错误写文本。
    """
    if args.json_output:
        payload: dict[str, Any] = {
            "ok": False,
            "code": code,
            "message": message,
            "exit_code": exit_code,
        }
        if extra:
            payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"[collect] {message}", file=sys.stderr)
    return exit_code


def _collect_impl(args: argparse.Namespace) -> int:
    """`collect` 的主流程：校验 → 抓数落盘 → 灌库 → 输出。

    功能：
        拆出来是为了让 `cmd_collect` 只管异常翻译，主流程线性可读。校验全部
        前置：参数、只读区、目标库结构都在**抓数之前**判完——抓一次全池要十几
        分钟，跑到最后才发现库没建，纯属浪费别人的停电窗口。

    参数：
        args: 见 `cmd_collect`。

    返回：
        0 成功；2 抓取失败或灌库坏行或快照全缺；3 数据源不可用。

    异常：
        `UsageError`: `--workers` 越界、`--out` 落在只读区。
        `DataMissingError`: universe 源不存在、目标库未初始化。
        `GateFailure`: 腾讯整体不可用。

    副作用：
        建目录写文件、写 `bar` 表、打印。
    """
    if args.workers < 2 or args.workers > 32:
        raise UsageError(f"collect 的 --workers 只能是 2~32，收到 {args.workers}")

    out_dir = Path(args.out) if args.out else config.COLLECT_OUT_DIR
    # 写入权红线：只读区一律拒写，在 mkdir 之前拦下，绝不靠 ACL 碰巧挡住
    _reject_readonly_out(out_dir)
    db_path = Path(args.db) if args.db else config.DB_PATH

    # 目标库结构必须在抓数之前验完：抓一次全池要十几到二十几分钟，跑到最后才
    # 发现库没建，等于白烧一个窗口。验完立刻断开，灌库时再连——中间那段时间
    # 不该占着连接，否则 SQLite 的 -wal 会一直挂着，别人没法 checkpoint
    probe_conn = db.connect(db_path)
    try:
        _require_bar_table(probe_conn, db_path)
    finally:
        probe_conn.close()

    started = time.monotonic()
    stat = fetch.collect_all(out_dir, workers=args.workers)
    fetch_elapsed = time.monotonic() - started

    # 腾讯整体不可用：一只都没落盘却有失败计数，说明不是个别断连而是源整体挂了。
    # 契约 D.5.3 给它单列一个 code（source_unavailable，退出码 3），不能混进
    # fetch_failed——后者是「抓了但有几只没抓到」可重跑补，前者重跑无用须报警。
    # **必须在灌库之前判**：stocks=0 时 first_day 是空串，拿它去灌库只会把
    # 「源挂了」伪装成「灌了 0 行」的成功，退出码就变成 0 了
    if stat.stocks == 0 and stat.fail > 0:
        return _emit_collect_failure(
            args,
            "source_unavailable",
            f"腾讯行情源整体不可用：stocks=0 fail={stat.fail}，一只都没抓到",
            3,
            extra={"fail": stat.fail, "elapsed_sec": round(time.monotonic() - started, 1)},
        )

    conn = db.connect(db_path)
    try:
        _require_bar_table(conn, db_path)
        with _source_root(out_dir):
            ingest_stat = store.ingest_since(conn, stat.first_day, rebuild_from=None)
    finally:
        conn.close()
    elapsed = time.monotonic() - started

    payload = {
        "ok": True,
        "exit_code": 0,
        "as_of": stat.last_day,
        "generated_at": _now_iso_text(),
        "elapsed_sec": round(elapsed, 1),
        "fetch_sec": round(fetch_elapsed, 1),
        "stocks": stat.stocks,
        "etf": stat.etf,
        "index": stat.index,
        "fail": stat.fail,
        "wind_got": stat.wind_got,
        "tencent_fallback": stat.tencent_fallback,
        # 契约 D.5.3：只数与代码列表两个字段都要，字符串塞不下两种事实
        "suspended": {"count": len(stat.suspended), "codes": list(stat.suspended)},
        "gaps": {"count": len(stat.gaps), "codes": list(stat.gaps)},
        "rows_inserted": ingest_stat.rows,
        "bad_rows": ingest_stat.bad,
        "files": stat.files,
        "first_day": stat.first_day,
        "last_day": stat.last_day,
        "db": str(db_path),
        "db_size_mb": _db_size_mb(db_path),
        "out_dir": str(out_dir),
    }
    # 退出码先定：契约 J-03 要求 stdout 只有一行，绝不能先打成功 JSON 再补失败 JSON。
    # 抓数先于灌库，故 fetch_failed 优先于 gate_failure（契约 D.5.3 的「按先发生者报」）
    if stat.fail:
        failure_code, failure_message, exit_code = (
            "fetch_failed",
            f"有 {stat.fail} 只抓取失败",
            2,
        )
    elif ingest_stat.bad:
        failure_code, failure_message, exit_code = (
            "gate_failure",
            f"灌库有 {ingest_stat.bad} 行解析失败被跳过",
            2,
        )
    else:
        failure_code, failure_message, exit_code = "", "", 0

    if args.json_output:
        if exit_code:
            payload["ok"] = False
            payload["exit_code"] = exit_code
            payload["code"] = failure_code
            payload["message"] = failure_message
        print(json.dumps(payload, ensure_ascii=False))
    else:
        # 契约 D.7：三行结果写 stdout，失败明细留 stderr
        print(
            f"[collect] as_of={stat.last_day} stocks={stat.stocks} "
            f"etf={stat.etf} index={stat.index} fail={stat.fail}"
        )
        print(
            f"[collect] snapshot wind={stat.wind_got} tencent={stat.tencent_fallback} "
            f"suspended={len(stat.suspended)} gaps={len(stat.gaps)}"
        )
        print(
            f"[collect] rows={ingest_stat.rows} inserted, elapsed={elapsed:.2f}s, "
            f"db={_db_size_mb(db_path):.1f}MB, out={out_dir}"
        )
        if exit_code:
            print(f"[collect] {failure_message}（退出码 {exit_code}）", file=sys.stderr)
    return exit_code


def _reject_readonly_out(out_dir: Path) -> None:
    """拒绝把采集产物写进只读区。

    功能：
        需求单与派工都定死了写入权：`D:\\AI文档\\BOT` 整个目录归数据收集员，
        本程序只读不写。**必须在建目录之前主动判**——只靠文件系统 ACL 挡的话，
        失败形态是 `PermissionError`（退出码 1 但错误类型不对，且会先建出一半
        目录、留下半成品）。这里判定命中的一律抛 `UsageError`（退出码 1），
        一个目录都不创建。

        四种绕过写法都要拒：绝对路径直指 trade_data、只读区根自身
        `D:\\AI文档\\BOT`、带 `..` 的相对穿越、大小写变体（Windows 路径不区分
        大小写）。所以先用 `os.path.realpath()` 把 `..` 与符号链接展开成绝对
        值，再用 `os.path.normcase` 统一大小写后比较前缀。

    参数：
        out_dir: 用户指定的落盘目录（`--out` 或 `config.COLLECT_OUT_DIR`）。

    返回：无。

    异常：
        `UsageError`: 落盘目录落在只读区 `D:\\AI文档\\BOT` 之内（含根本身）。

    副作用：无（只做判定，不建目录、不写文件）。
    """
    # 只读区根，展开成绝对路径并统一大小写，供前缀比较
    readonly_root = os.path.normcase(os.path.realpath(config.BOT_ROOT))
    # 落盘目录同样展开；strict=False 允许路径尚不存在（本函数此时还没建它）
    target = os.path.normcase(os.path.realpath(out_dir))
    # 命中的两种形态：等于根，或在根之下。用 os.sep 结尾比，避免 D:\AI文档\BOT2 误判
    if target == readonly_root or target.startswith(readonly_root + os.sep):
        raise UsageError(
            f"落盘目录不得指向只读区 {config.BOT_ROOT}，请用本仓库 data/ 下的路径；"
            f"收到 {out_dir}"
        )


@contextmanager
def _source_root(root: Path) -> Iterator[None]:
    """临时把「K 线源目录」指向 `root`。

    功能：
        `store.ingest_all` / `ingest_since` 的签名被
        `tests/unit/test_ingest_store.py:587-590` 逐字锁死（只允许
        `conn` / `conn, since_date, rebuild_from`），因此不能加「源目录」参数。
        而 `csvio.dataset_dir()` 每次调用都读 `config.TRADE_DATA_DIR`，所以临时
        改写这个常量即可让灌库指向刚抓完的目录，退出时原样还原。

        不用 monkeypatch 是为了不把测试库拖进运行时代码；`try/finally` 保证
        异常路径也还原，避免同进程内后续调用读到被改过的路径。

    参数：
        root: 临时充当「K 线源根目录」的路径。

    返回：无（作为上下文管理器使用）。

    异常：
        `DataMissingError`: `root` 下缺 `daily` / `etf` / `index` 任一个子目录。

    副作用：
        进程内改写并还原 `config.TRADE_DATA_DIR`。
    """
    for kind in csvio.KLINE_KINDS:
        if not (root / kind).is_dir():
            raise DataMissingError(f"抓数落盘目录缺 {kind} 子目录：{root}")
    original = config.TRADE_DATA_DIR
    config.TRADE_DATA_DIR = root
    try:
        yield
    finally:
        config.TRADE_DATA_DIR = original


def _now_iso_text() -> str:
    """取当前本地时间，格式化成 ISO 8601 带 `+08:00` 偏移。

    功能：
        `--json` 的 `generated_at` 按契约 D.4 必须用 ISO 形态（`2026-12-06T21:46:18+08:00`），
        固定 `+08:00` 不用 `Z`。**这与 `_now_text()` 不是同一字段的两种写法**：
        `meta.json` 是跨系统对账用（老形态），JSON 是程序消费用（ISO），
        契约明确要求两处分别处理，不能共用同一个函数。

        `time.strftime("%z")` 在部分平台返回空串，不能依赖它拼偏移，所以偏移
        直接写死 `+08:00`——本程序只在中国境内单机运行，没有跨时区需求。

    参数：无。

    返回：
        形如 `2026-12-06T21:46:18+08:00` 的字符串。

    异常：无。

    副作用：无。
    """
    return time.strftime("%Y-%m-%dT%H:%M:%S") + _LOCAL_UTC_OFFSET
