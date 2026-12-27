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
import csv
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
from stockgroup.cli.schema import (
    _current_schema_version,
    _display_path,
    _expected_table_columns,
    _verify_schema,
)
from stockgroup.data import check, csvio, db, fetch, ingest_hub, store
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import DataMissingError, GateFailure, UsageError
from stockgroup.screener.tier import (
    detail_columns,
    funnel_stages,
    rows_to_csv_lines,
    screen,
    self_check,
    to_payload,
)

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
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )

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

    # ingest 的裁决点（全函数只读一次）：program 只灌抓数落盘目录（COLLECT_OUT_DIR），
    # legacy 仍读旧源。program 缺数据一律退 3，绝不回落 legacy 目录
    ingest_source = config.source_of("ingest")
    source_root = (
        config.COLLECT_OUT_DIR if ingest_source == "program" else config.TRADE_DATA_DIR
    )
    if ingest_source == "program":
        if not source_root.is_dir():
            raise DataMissingError(f"ingest=program：抓数落盘目录不存在：{source_root}")
        # csvio.list_kline_codes 读 config.TRADE_DATA_DIR，需在切换后的上下文里找 CSV
        with _source_root(source_root):
            has_kline = any(csvio.list_kline_codes(kind) for kind in csvio.KLINE_KINDS)
        if not has_kline:
            raise DataMissingError(
                f"ingest=program：抓数落盘目录里没有任何 K 线 CSV：{source_root}"
            )
    if not source_root.is_dir():
        raise DataMissingError(f"行情源目录不存在：{source_root}")

    db_path = Path(args.db) if args.db else config.DB_PATH
    conn = db.connect(db_path)
    started = time.monotonic()
    try:
        # bar 表由 init 建，不是 ingest 建的：没初始化就直连会崩在
        # "no such table: bar" 上，用户看到 traceback 且与用法错误同退出码 1
        _require_bar_table(conn, db_path)
        if ingest_source == "program":
            # 灌库期间把 csvio 读取的源目录切到 COLLECT_OUT_DIR，退出自动还原
            with _source_root(source_root):
                stat = _run_ingest_stat(conn, args)
        else:
            stat = _run_ingest_stat(conn, args)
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
        print(
            f"[ingest] {mode} since {args.as_of.isoformat()}, from {stat.files} files"
        )
    print(
        f"[ingest] rows={stat.rows} inserted, elapsed={elapsed:.2f}s, "
        f"db={_db_size_mb(db_path):.1f}MB"
    )
    if stat.bad:
        print(f"[ingest] bad={stat.bad} 行解析失败已跳过（退出码 2）", file=sys.stderr)
        return 2
    return 0


def _run_ingest_stat(conn: Any, args: argparse.Namespace) -> store.IngestStat:
    """按参数选择全量或增量灌库，返回统计结果。

    功能：
        把 `cmd_ingest` 里的两条 `store.ingest_*` 调用集中成一处，
        便于 program 模式在同一上下文里把 `config.TRADE_DATA_DIR` 指向
        `COLLECT_OUT_DIR` 后再调用，同时保留 `--full` 的 rebuild 语义。

    参数：
        conn: 已打开且已确认有 `bar` 表的连接。
        args: 已校验的 `ingest` 命名空间（含 `all_dates` / `as_of` / `full`）。

    返回：
        `store.IngestStat` 统计对象（文件数、写入行数、坏行数）。

    异常：
        `DataMissingError` / `ContractError` 等由 `store.ingest_*` 原样透传。

    副作用：
        写 `bar` 表；不关闭连接（开关由调用方负责）。
    """
    if args.all_dates:
        return store.ingest_all(conn)
    since_date = args.as_of.isoformat()
    # --full 的删除交给 store，与灌入同事务（W33 P0：分两个事务会只删不补）
    return store.ingest_since(
        conn,
        since_date,
        rebuild_from=since_date if args.full else None,
    )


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
    """`ingest-hub`：把 `data_hub/` 区间内的全部数据集灌进派生层 25 张表。

    功能：
        转调 `data/ingest_hub.py::ingest_range`，把「怎么读、怎么转、怎么算缺口」
        全留在那个模块，本函数只做三件事：区间合法性校验、库初始化校验、
        拼两行标准输出并翻退出码。

        输出两行（`contracts/cli-contracts.md:124-149` 命令 4）：
        第一行按 `JUDGE_DATASETS` 的关键顺序列出 11 类数据集的入档份数；
        第二行给出 11 类全齐的交易日数、4 张核心表全齐的交易日数、缺口条数。
        所有数字都由 `HubIngestStat` 现算，本函数不写死任何锚点值。

    参数：
        args: 含 `date_from`、`date_to`、`db`、`hub_db` 的命名空间；目标库取法
            见 `_resolve_ingest_hub_db`（`--hub-db` > `--db` > 缺省派生层库）。

    返回：
        进程退出码：0 成功。

    异常：
        `UsageError`: `--from` 晚于 `--to`（参数写反，属用法错误，退出码 1）。
        `DataMissingError`: 派生层根目录不存在、区间内一个交易日都没有，
            或目标库尚未初始化（缺 `ingest_gap` 表），退出码 3。
        `ContractError`: 某份 meta 的 `as_of` 与文件名不符，退出码 2。

    副作用：
        单事务写 24 张目标表与 `ingest_gap`；产生 `-wal`/`-shm` 旁文件；
        向标准输出打印两行汇总。
    """
    if args.date_from > args.date_to:
        # --from/--to 写反是常见手误，空区间会一路走到「找不到任何日期份」，
        # 报成数据缺失（退 3）而不是用法错误（退 1），排查方向完全错
        raise UsageError(
            f"ingest-hub 的 --from {args.date_from.isoformat()} 晚于 "
            f"--to {args.date_to.isoformat()}，请检查参数顺序"
        )

    # 派生层源按 hub 开关裁决：legacy 读 BOT 只读区，program 读自产 data/hub
    source_root = config.hub_root()
    if not source_root.is_dir():
        raise DataMissingError(f"派生层源目录不存在：{source_root}")

    # 目标库取法见 `_resolve_ingest_hub_db`：按 --hub-db > --db > 缺省派生层库
    db_path = _resolve_ingest_hub_db(args)
    conn = db.connect(db_path)
    started = time.monotonic()
    try:
        # ingest_gap 由迁移 014 建，不是 ingest-hub 建的：未初始化就直连会崩在
        # "no such table: ingest_gap" 上，用户看到 traceback 且与用法错误同码
        _require_hub_tables(conn, db_path)
        # 源根由 `ingest_range` 自己按 `config.hub_root()` 裁决（与上面校验同一来源）；
        # 这里不再显式传参——历史调用与既有测试均按三位置参数桩替换本函数
        stat = ingest_hub.ingest_range(conn, args.date_from, args.date_to)
    finally:
        conn.close()
    elapsed = time.monotonic() - started

    counts = " ".join(
        f"{short}={stat.counts.get(short, 0)}" for short in ingest_hub.JUDGE_DATASETS
    )
    print(f"[ingest-hub] {counts}")
    print(
        f"[ingest-hub] days_all_tables={stat.days_all_tables} "
        f"days_core_only={stat.days_core_only} gaps_written={stat.gaps_judged}"
    )
    print(
        f"[ingest-hub] scanned={stat.files} ingested={stat.ingested} "
        f"rows={sum(stat.rows.values())} gaps_total={stat.gaps_total} "
        f"elapsed={elapsed:.2f}s db={_db_size_mb(db_path):.1f}MB",
        file=sys.stderr,
    )
    return 0


def cmd_migrate_history(args: argparse.Namespace) -> int:
    """`migrate-history`：把外部只读区的历史数据一次性搬进本仓。

    功能：
        转调 `data/migrate_history.py::run_migrate_history`，四段（`bar` 整表
        重建 / 派生层复制 + 灌库 / 产物归档 / 账本补齐）由那个模块按顺序执行。
        本函数只提供一件事：把 `bar` 重建闭包交给它——重建要先临时改写
        `config.TRADE_DATA_DIR` 指向命令行给的 K 线源根，再调被测试锁死签名的
        `store.ingest_since(conn, since, rebuild_from=...)`。临时改写的上下文
        管理器 `_source_root` 留在本文件，是因为 `data/` 下的模块不得出现
        `TRADE_DATA_DIR` 常量名（`tests/integration/test_no_bot_dependency.py`
        的 `BOT_CONSTANT_ALLOWLIST` 不含新模块，出现即红）。

    参数：
        args: 含 `trade_src`、`hub_src`、`group_src`、`sections`、`date_from`、
            `date_to`、`db`、`hub_db`、`dry_run`、`json_output` 的命名空间。

    返回：进程退出码，0 成功。

    异常：
        `DataMissingError`: 源目录不存在、库未初始化或缺行情。
        `UsageError`: 分段名非法或区间倒置。
        `ContractError`: `bar` 重建后重复组非 0、派生层 meta 不一致，或账本
            与简报对不上。

    副作用：见 `run_migrate_history`；本函数另在重建期间临时改写并还原
        `config.TRADE_DATA_DIR`。
    """
    from stockgroup.data import migrate_history

    def ingest_bar(conn: sqlite3.Connection) -> None:
        """在临时源根下把 `bar` 整表重灌。"""
        with _source_root(Path(args.trade_src)):
            store.ingest_since(
                conn,
                migrate_history.BAR_SINCE.isoformat(),
                rebuild_from=migrate_history.BAR_REBUILD_FROM,
            )

    return migrate_history.run_migrate_history(args, ingest_bar)


def _resolve_ingest_hub_db(args: argparse.Namespace) -> Path:
    """取 `ingest-hub` 的目标库路径。

    功能：
        按优先级定目标库：`--hub-db` > `--db` > `config.HUB_DB_PATH`。

        中间那一档是**向后兼容**，不是顺手多写一个分支：2026-12-12 之前本命令
        只有 `--db`，历史回执与那次重建测试都用 `ingest-hub --db tmp/xxx.db`
        把数据灌到指定库（`docs/架构/_回执_20261212_W183.md:108`）。若改成只认
        `--hub-db`，这些既有调用会被静默改道去写生产派生层库，属事故。

        两者都没给才落缺省派生层库，与契约 `cli-contracts.md:839`
        「`--db` 与 `--hub-db` 都可单独指定」一致——本命令的 `--db` 语义历来是
        「灌到哪个库」，所以只给 `--db` 时灌库目标就是那个库。

    参数：
        args: 含 `hub_db`、`db`（都可能为 None，也可能缺该属性）的命名空间。

    返回：
        目标库路径（可能尚未存在于磁盘）。

    异常：无。

    副作用：无，纯路径解析。
    """
    raw_hub = getattr(args, "hub_db", None)
    if raw_hub:
        return Path(raw_hub)
    raw_db = getattr(args, "db", None)
    if raw_db:
        return Path(raw_db)
    return config.HUB_DB_PATH


def _require_hub_tables(conn: sqlite3.Connection, db_path: Path) -> None:
    """确认目标库里已有派生层写入所需的表，缺表就按「数据缺失」退出。

    功能：
        派生层 25 张表与 `ingest_gap` 都由 `init` 的迁移脚本建，不是 `ingest-hub`
        建的。未初始化就灌库会崩在 `no such table: universe` 上——那是 traceback，
        且与用法错误共用退出码 1，脚本无法分辨。故在写入前先探一次表是否齐全，
        缺表抛 `DataMissingError`（退出码 3，与「源目录缺失」同类语义）。

        **不建表、不删库**：建表是 `init` 的职责，这里静默补建会让「init 漏跑」
        这个真问题消失；删库更不行，那个文件可能还装着别的东西。

    参数：
        conn: 已连接的库连接。
        db_path: 库文件路径，仅用于错误消息里指名是哪个库。

    返回：无。

    异常：
        `DataMissingError`: 任一必需表不存在。

    副作用：无，只读 `sqlite_master`。
    """
    tables = (
        "universe",
        "tradable_pool",
        "snapshot",
        "moneyflow",
        "price_index",
        "valuation",
        "valuation_percentile",
        "valuation_watchlist",
        "financial_indicator",
        "f10",
        "f10_board",
        "event_lhb",
        "event_block",
        "event_audit",
        "event_bank",
        "event_connect",
        "policy",
        "financial_statement_balance",
        "financial_statement_balance_fin",
        "financial_statement_cashflow",
        "financial_statement_income",
        "financial_derived",
        "financial_working_capital",
        "ingest_gap",
    )
    present = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    missing = [name for name in tables if name not in present]
    if missing:
        raise DataMissingError(
            f"目标库尚未初始化（缺表 {missing}）：{db_path}；"
            f"请先执行 python -m stockgroup init --db {db_path}"
        )


def cmd_check(args: argparse.Namespace) -> int:
    """`check`：跑十项数据门禁，输出单行摘要。

    功能：
        转调 `data/check.py::run_check`，本函数只做三件事：源目录存在性校验、
        按 `--json` 选输出形态、把「FAIL≠0 或 mismatch≠0」翻成退出码 2。

        判据只有 `FAIL == 0` 且 `mismatch == 0`（`cli-contracts.md` 命令 5「验收」）。
        `gaps` 是当日事实、**不设上限、不参与判定**——把它当阈值会让「数据本来
        就有缺口」的日子整轮报警，而缺口多少与数据对不对是两件事。

        文本模式的输出与旧脚本 `check_daily.py` 逐行同构（ok / BAD / note 三段加
        摘要行），这样「新实现 vs 旧脚本」的验收可以逐行 diff；`--json` 时按
        契约 D.1 只往标准输出打一行 JSON，人读三段改写标准错误。

    参数：
        args: 含 `as_of`（已归一化的 date）、`json_output`（bool）的命名空间。
            `--db` 由通用选项提供，但 `check` 校验的是外部派生层而非库内数据，
            故不读取它。

    返回：
        进程退出码：门禁通过 0；`FAIL≠0` 或 `mismatch≠0` 为 2。

    异常：
        `DataMissingError`: 派生层根目录不存在（退出码 3）——那是「数据没到」，
            与「数据在但不对」的 2 必须可区分，否则流水线不知道该重跑抓数还是报警。

    副作用：
        只读派生层 CSV / meta / gaps；向标准输出（或标准错误）写文本。
    """
    # gate=legacy：跳过程序门禁，退出码 0，不读派生层、不调用 run_check
    if not check.gate_enabled():
        if args.json_output:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "exit_code": 0,
                        "as_of": args.as_of.strftime(config.DATE_FORMAT_DASHED),
                        "skipped": True,
                        "skip_reason": "gate=legacy",
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print("[check] gate=legacy：跳过程序门禁（check.run_check 未调用）")
        return 0

    # 派生层源按 hub 开关裁决：legacy 读 BOT 只读区，program 读自产 data/hub
    source_root = config.hub_root()
    if not source_root.is_dir():
        raise DataMissingError(f"派生层源目录不存在：{source_root}")

    result = check.run_check(args.as_of)
    exit_code = 0 if result.is_ok else 2

    if args.json_output:
        payload: dict[str, Any] = {
            "ok": result.is_ok,
            "exit_code": exit_code,
            "as_of": result.as_of.isoformat(),
            "rows": result.rows,
            "mismatch": result.mismatch,
            "gaps": result.gaps,
            "fail": result.fail,
            "details": [
                {
                    "kind": finding.kind,
                    "dataset": finding.dataset,
                    "code": finding.code,
                    "field": finding.field,
                    "expected": finding.expected,
                    "actual": finding.actual,
                    "missing_reason": finding.missing_reason,
                    "message": finding.message,
                }
                for finding in result.details
            ],
        }
        if not result.is_ok:
            payload["code"] = "gate_failure"
            payload["message"] = (
                f"门禁未过：FAIL={result.fail} mismatch={result.mismatch}，"
                f"判据要求两者都为 0"
            )
        # 契约 D.1：--json 时标准输出只有这一行，人读明细一律改写标准错误
        for line in result.passed:
            print(f"  ok   {line}", file=sys.stderr)
        for line in result.failures:
            print(f"  BAD  {line}", file=sys.stderr)
        for line in result.notes:
            print(f"  note {line}", file=sys.stderr)
        print(json.dumps(payload, ensure_ascii=False))
        return exit_code

    # 文本模式：三段明细 + 摘要行全部写标准输出，与 check_daily.py:483-488 同构。
    # 三段**必须各自无条件 print 一次**（即使该段为空也打一个空行）——旧脚本就是这么写的，
    # 空段少打一个空行会让「新实现 vs 旧脚本」的逐行 diff 出现 1 行差异，
    # 验收时无法用 diff 直接证明等价。这是格式对齐，不是多余空行。
    print("\n".join(f"  ok   {line}" for line in result.passed))
    print("\n".join(f"  BAD  {line}" for line in result.failures))
    print("\n".join(f"  note {line}" for line in result.notes))
    print()
    print(result.summary_line())
    return exit_code


def cmd_trader(args: argparse.Namespace) -> int:
    """`trader`：单个交易员跑一次决策（`--commit` 时写五处持久状态，默认只读）。

    功能：转调 `cli/trader_run.py::run_trader`；函数体不放本文件，只因本文件已超
        `plan.md` Q-23 的单文件 600 行上限。
    参数：args 含 `trader_id`、`as_of`（date）、`commit`（bool，缺省 False）、
        `db`、`json_output`。
    返回：进程退出码，成功 0；异常由 `cli.main()` 按类型翻码。
    异常：`DataMissingError`：库或必需表不在；`GateFailure`：账户行缺、等式不平，
        或落库时持仓行缺失 / 现金重放为负。
    副作用：读库与只读区 CSV，打印结果；`--commit` 时写 `trade` / `holding` /
        `ratchet` / `stopcount` 四表并回写 `account.cash_cents`，不加则一行都不写。
    """
    from stockgroup.cli.trader_run import run_trader

    return run_trader(args)


def cmd_settle_buys(args: argparse.Namespace) -> int:
    """`settle-buys`：把买入成交计划落库（`--commit` 时写四表并回写现金）。

    功能：转调 `cli/trader_run.py::settle_buys_run`；函数体不放本文件，只因本文件
        已超 `plan.md` Q-23 的单文件 600 行上限。
    参数：args 含 `trader_id`、`as_of`（date）、`plan`（`--plan` 文件路径，必填）、
        `commit`（bool，缺省 False）、`db`、`json_output`。
    返回：进程退出码，成功 0；异常由 `cli.main()` 按类型翻码。
    异常：`DataMissingError`：库不在；`UsageError`：`--plan` 文件不存在或不是
        合法 JSON 数组；`GateFailure`：缺表、账户行缺、计划缺键、持仓行状态不符、
        或现金重放为负。
    副作用：读 `--plan` 文件与行情；打印回执；`--commit` 时逐笔写 `trade` /
        `holding` / `ratchet` / `stopcount` 四表并回写 `account.cash_cents`，
        不加则一行都不写。
    """
    from stockgroup.cli.trader_run import settle_buys_run

    return settle_buys_run(args)


def cmd_settle_orders(args: argparse.Namespace) -> int:
    """`settle-orders`：执行上一交易日挂单计划（契约命令 15）。

    功能：
        转调 `cli/settle_orders.py::run_settle_orders`，读上一交易日 trader 文件
        的 `orders` 与历史 carry、按 A/B 两类判成交；`--commit` 时先落库后写 carry。
        函数体不放本文件，只因本文件已超 `plan.md` Q-23 的单文件 600 行上限。

    参数：
        args: 含 `trader_id`、`as_of`（date，执行日）、`commit`（bool，缺省 False）、
            `db`、`json_output`。

    返回：
        进程退出码：0 判定完成；2 门禁失败；3 数据缺失。

    异常：
        无（`--json` 的失败形态在 `run_settle_orders` 内转成退出码；文本模式的
        `DataMissingError` / `GateFailure` 重新抛出，由 `cli.main()` 翻码）。

    副作用：
        读库与 outputs 产物；`--commit` 时写 `trade` / `holding` / `ratchet` /
        `stopcount` 与 `account.cash_cents`，并写
        `data/outputs/<执行日紧凑>/orders_carry_<id>_<执行日紧凑>.json`。
    """
    from stockgroup.cli.settle_orders import run_settle_orders

    return run_settle_orders(args)


def cmd_screen(args: argparse.Namespace) -> int:
    """`screen`：股票筛选与十判据分档。

    功能：
        取数 → 调 `screener.tier.screen()` → 打印契约 §8.2 的五行走标准输出 →
        写「全量明细 csv」与「screen json」两份产物 → 按自检结论给退出码。

        严格分层：本函数**不含任何判据算式**，十判据与分档全在
        `screener/fundamental.py` / `money_tech.py` / `tier.py` 里；这里只做
        取数装配、落盘与输出（`cli-contracts.md` 命令 7 的「实现入口」一节）。

        stdout 五行里 `sum` 后面的 `OK` / `MISMATCH` 是 `self_check()` 的返回
        值决定的，**不是手写字面量**——契约 §8.2 明确要求它是程序自检的产物。

    参数：
        args: 含 `as_of`（`date`，已由 `parse_date()` 归一化两种日期格式）、
            `db`（可选库路径字符串）、`json_output`（是否 `--json`）、
            `detail_csv`（可选副本路径，默认 None）。

    返回：
        进程退出码：自检全过为 `0`；任一条 S-1~S-11 不成立为 `2`
        （契约附录 B：`2` 是「数据在但不对」的门禁失败码）。

    异常：
        `DataMissingError`: 库文件不存在、派生层根目录不存在（退出码 3）。
        `GateFailure`: 库在但 `bar` 表缺、或 `rows` 只数与 `pool` 不等（退出码 2）。
        `UsageError`: `--detail-csv` 指向只读区 `D:\\AI文档\\BOT`（退出码 1）。

    副作用：
        建 `data/outputs/<YYYYMMDD>/` 目录；写该目录下两份产物，给了
        `--detail-csv` 时再写一份副本；向标准输出打印五行（`--json` 时改为
        一行 JSON 加标准错误里的五行）；只读 `data_hub` 与行情库，不写它们。
    """
    # screen=legacy：先于打开库判定，不回落程序筛选
    if config.source_of("screen") == "legacy":
        return _screen_legacy(args)

    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )
    hub_source = config.hub_root()
    if not hub_source.is_dir():
        raise DataMissingError(f"派生层源目录不存在：{hub_source}")

    # 产物目录按紧凑日期命名（契约：`data/outputs/<d>/`，<d> 为 YYYYMMDD）。
    # 只读区红线在 mkdir 之前判——建出一半目录再报错会留下半成品
    day_text = args.as_of.strftime(config.DATE_FORMAT_COMPACT)
    out_dir = config.OUTPUTS_DIR / day_text
    detail_path = Path(args.detail_csv) if args.detail_csv else None
    _reject_readonly_out(out_dir)
    if detail_path is not None:
        _reject_readonly_out(detail_path.parent)

    port: HubDataPort | None = None
    try:
        port = HubDataPort(db_path)
        # S-13 要打印的两个池数：全池（含 ST 与退市整理）与 tradable==1 过滤后
        pool_raw = len(port.pool(args.as_of.strftime(config.DATE_FORMAT_DASHED)))
        # 全池为空说明当日池文件根本没到（`HubDataPort.pool()` 无当日份返回空列表），
        # 属契约附录 B 的「数据缺失」而不是「数据在但不对」：必须退 3 让流水线去重跑
        # 抓数。若放任它继续，四档全 0 会让 sum==pool==0 自检通过、退 0，
        # 「没数据」被伪装成「筛完了」，下游报告会拿着 0 只票当成功结果
        if pool_raw == 0:
            raise DataMissingError(
                f"派生层当日无标的池：{args.as_of.isoformat()}，请先补当日数据"
            )
        result = screen(args.as_of, port)
    finally:
        if port is not None:
            port.close()

    ok, problems = self_check(result)
    # 五行里的判定字面量由自检结果给出，两行各自可独立是 OK/MISMATCH
    main_ok = result.main.total == result.pool
    east_ok = result.east.total == result.pool
    main_tail = "OK" if main_ok else "MISMATCH"
    east_tail = "OK" if east_ok else "MISMATCH"

    # 明细行只算一次，两份副本共用（设计 §9.1：不重算）
    csv_lines = rows_to_csv_lines(result)
    csv_path = out_dir / f"全量明细_{day_text}.csv"
    json_path = out_dir / f"screen_{day_text}.json"
    _write_detail_csv(csv_path, csv_lines)
    if detail_path is not None:
        _write_detail_csv(detail_path, csv_lines)

    # payload 先填 detail_csv 再落盘：--json 与 screen_<d>.json 同源（S-9）
    payload: dict[str, Any] = to_payload(result)
    payload["detail_csv"] = (
        _display_path(detail_path) if detail_path is not None else None
    )
    # 漏斗只新增一个键：既有 as_of/pool/main/east/m1_mode/board_other 一字不动。
    # 取不到逐只判据（result 没有 rows）时不写该键——缺的就是缺的，不拿 0 编一层
    if getattr(result, "rows", None) is not None:
        payload["funnel"] = funnel_stages(result, pool_raw)
    _write_screen_json(json_path, payload)

    # 装配 stdout 五行（契约 §8.2 的 S-1 具体形态，逐字对齐）
    lines = [
        f"[screen] as_of={result.as_of} pool={result.pool}",
        (
            f"[screen] main  : A={result.main.tier_a}  B={result.main.tier_b}  "
            f"C={result.main.tier_c}  D={result.main.tier_d}  "
            f"sum={result.main.total} {main_tail}"
        ),
        (
            f"[screen] east  : A={result.east.tier_a}  B={result.east.tier_b}  "
            f"C={result.east.tier_c}  D={result.east.tier_d}  "
            f"sum={result.east.total} {east_tail}"
        ),
        (
            f"[screen] m1_mode: full={result.m1_mode_full} lite={result.m1_mode_lite} "
            f"none={result.m1_mode_none}  "
            f"(suspended={result.m1_mode_none_suspended} / "
            f"no_source={result.m1_mode_none_no_source})"
        ),
        f"[screen] board_other: {result.board_other}",
    ]
    # S-13 的两个池数：全池与可交易池必须不等，等式成立即说明过滤没生效
    pool_line = (
        f"[screen] pool_raw={pool_raw} (tradable={result.pool}) "
        f"{'OK' if pool_raw != result.pool else 'MISMATCH'}"
    )

    exit_code = 0 if ok else 2
    if args.json_output:
        # 契约 D.1：--json 时标准输出只有一行，人读明细一律改写标准错误
        for line in lines:
            print(line, file=sys.stderr)
        print(pool_line, file=sys.stderr)
        for problem in problems:
            print(f"  BAD  {problem}", file=sys.stderr)
        payload["ok"] = ok
        payload["exit_code"] = exit_code
        if not ok:
            payload["code"] = "gate_failure"
            payload["message"] = f"筛选自检未过：{len(problems)} 条不成立，判据要求全过"
            payload["details"] = problems
        print(json.dumps(payload, ensure_ascii=False))
        return exit_code

    for line in lines:
        print(line)
    print(pool_line)
    for problem in problems:
        print(f"  BAD  {problem}")
    return exit_code


def _write_detail_csv(path: Path, lines: list[list[str]]) -> None:
    """把逐只明细写成 UTF-8 无 BOM 的 CSV。

    功能：
        契约 §九 要求 `全量明细_<d>.csv` 恒写、`--detail-csv` 是它的副本。
        编码取 `utf-8`（**不是 `utf-8-sig`**）：对外交付口径是「无 BOM」，
        而读取侧 `csvio.read_csv()` 用 `utf-8-sig` 读，两种都能读 BOM 文件、
        但写 BOM 会让下游按字节比 md5 时对不上。

        换行用 `newline=''` + csv 默认 `\\r\\n`：这**不是**仓库源码那类「整篇
        CRLF」问题——CSV 是数据产物、不进 git，RFC 4180 就要求 CRLF。

    参数：
        path: 目标 CSV 路径；父目录由本函数创建。
        lines: `rows_to_csv_lines()` 的结果，不含表头，每行一个字符串列表。

    返回：无。

    异常：
        `OSError`: 目录建不出来或文件写不进（磁盘满、权限不足）。

    副作用：
        建父目录；覆盖写该文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(detail_columns())
        writer.writerows(lines)


def _write_screen_json(path: Path, payload: dict[str, Any]) -> None:
    """把筛选摘要写成 `screen_<d>.json`。

    功能：
        `sort_keys=True` 是 S-8「连跑两次逐字段一致」的前提——键序不稳定会让
        两次产物的字节不同，幂等比对就失效。`ensure_ascii=False` 让中文板块名
        直接可读（`沪主板` 而非 `\\u6caa...`）。

    参数：
        path: 目标 JSON 路径；父目录由本函数创建。
        payload: `to_payload()` 的返回值（`detail_csv` 已由调用方填好）。

    返回：无。

    异常：
        `OSError`: 目录建不出来或文件写不进。

    副作用：
        建父目录；覆盖写该文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _screen_legacy(args: argparse.Namespace) -> int:
    """转调 `screen=legacy` 正向适配器（N-1 映射定稿）。

    功能：
        把旧 Bot `tiered_<YYYYMMDD>.json` 适配成程序两份筛选产物；缺件退 3，
        解析/字段/一致性失败退 2，成功写成后退 0。不调用 `screener.tier.screen`，
        不回落程序筛选。

    参数：
        args: `screen` 命名空间（含 `as_of` / `db` / `json_output` / `detail_csv`）。

    返回：适配器退出码（成功恒为 0）。

    异常：
        `DataMissingError`: 旧 Bot 产物不存在（退 3）。
        `GateFailure`: 旧 Bot 产物存在但不可适配（退 2）。
        `UsageError`: 落盘目录指向只读区（退 1）。

    副作用：成功时写 `OUTPUTS_DIR/<d>/` 两份产物；失败时零写入。
    """
    from stockgroup.cli.legacy_screen import run_legacy_screen

    return run_legacy_screen(args)


def cmd_report(args: argparse.Namespace) -> int:
    """`report`：生成四份产物并做三项自检。

    功能：转调 `cli/report_run.py::run_report`；函数体不放本文件，只因本文件已超
        `plan.md` Q-23 的单文件 600 行上限（`commands.py` 1159 行，报告逻辑另有
        525 + 263 + 194 行，拆成 `report_run` / `report_io` / `report_mail` 三篇）。
    参数：
        args: 含 `as_of`（date）、`send_mail`（bool）、`db`、`json_output`。
    返回：进程退出码，0 全过；三项自检或发信任一不过为 2。
    异常：
        `DataMissingError`: 库、筛选摘要、全量明细不在（`cli.main()` 翻成 3）。
        `GateFailure`: 缺表、账户行缺失、四等式不平、微信版出现禁写内容（翻成 2）。
    副作用：写 `data/outputs/<YYYYMMDD>/` 下四份产物与两个 `_最新` 镜像。
    """
    from stockgroup.cli.report_run import run_report

    return run_report(args)


def cmd_run(args: argparse.Namespace) -> int:
    """`run`：一条命令跑完整个流水线。

    功能：
        转调 `pipeline/runner.py::run_pipeline`。七个阶段的编排、进度文件、
        `.lock` 取锁与 skip flag 全部在那篇里；函数体不放本文件，因为本文件
        行数已远超 `docs/规范/代码编写规范_20261204.md:495` 给 Python 单文件的
        600 行建议值（该值为软指标，超限须在回执写明行数与理由）。

        阶段业务**不在这里重写**：`run_pipeline` 转调本模块已有的 `cmd_collect` /
        `cmd_check` / `cmd_screen` / `cmd_report`（以 `--json` 形态取机器可读结果），
        交易员决策转调 `cli/trader_run.py`，全轮校验转调 `pipeline/gates.py`。
        这样「`run` 与逐条命令跑出来一致」是结构上只有一份实现。

    参数：
        args: 含 `as_of`（date）、`send_mail`（bool）、`force`（bool）、`db`、
            `json_output`（bool）。

    返回：
        进程退出码：0 全过；1 当日已完成且未给 `--force`；2 取锁失败、阶段门禁失败
        或要求发信而未实发；3 数据缺失（派生层未就绪、库没建）。

    异常：
        `DataMissingError`: 库文件不存在或派生层当日份缺失（`cli.main()` 翻成 3）。
        `GateFailure`: 门禁失败（`cli.main()` 翻成 2）。阶段内的失败由
            `run_pipeline` 就地转成 `FAILED.json` 与退出码，不再向此处抛。

    副作用：建 `data/outputs/<YYYYMMDD>/`；写进度文件、`FAILED.json`、`bar` 表、
        四份产物与两个镜像、skip flag；`--send-mail` 时连 SMTP。
    """
    from stockgroup.pipeline.runner import run_pipeline

    return run_pipeline(args)


def cmd_caliber_diff(args: argparse.Namespace) -> int:
    """`caliber-diff`：逐项比对两个交易日的口径并判定可比性。

    功能：转调 `cli/caliber_diff.py::run_caliber_diff`。五类归类、分区自检、
        产物读取与本命令的输出全部在那篇里；函数体不放本文件，因为本文件行数
        已远超 `docs/规范/代码编写规范_20261204.md:495` 给 Python 单文件的
        600 行建议值（该值为软指标，超限须在回执写明行数与理由）。
    参数：
        args: 含 `date_left`（date）、`date_right`（date）、`db`、`json_output`。
    返回：进程退出码，0 口径一致；2 不可比或自检不成立；3 数据缺失。
    异常：
        `DataMissingError`: 库、`caliber` 表或当日产物不在（`cli.main()` 翻成 3）。
        `GateFailure`: 归类自检不成立、产物结构不符（翻成 2）。
    副作用：只读库与 `data/outputs/` 产物，打印结果；不写任何表。
    """
    from stockgroup.cli.caliber_diff import run_caliber_diff

    return run_caliber_diff(args)


def cmd_bench(args: argparse.Namespace) -> int:
    """`bench`：性能与迁移边界自证，八项判据逐项现算再判线。

    功能：转调 `cli/bench.py::run_bench`。八条判据（B-1 库体积 / B-2 灌库耗时 /
        B-3 日期范围 / B-4 稀疏段 / B-5 同码 kind 校验 / B-6 最新日行数 /
        B-7 查询耗时 / B-8 分位表天数）全部从目标库现算，实现里不含任何具体
        日期、行数与码数常量；`SKIP` 是与 `FAIL` 并列的独立态，B-8 在未跑
        007+ 迁移的库上如实记 `SKIP` 而不判 `FAIL`。函数体不放本文件，因为
        本文件行数已远超 `docs/规范/代码编写规范_20261204.md:495` 给 Python
        单文件的 600 行建议值（该值为软指标，超限须在回执写明理由）。
    参数：
        args: 含 `db`（可选库路径）、`json_output`（是否 `--json`）、
            `with_ingest`（是否在临时库真测灌库耗时）。
    返回：进程退出码，0 全部 PASS 或 SKIP；2 任一 FAIL；3 库或 `bar` 表缺失。
    异常：
        `DataMissingError`: 库文件或 `bar` 表不在（`cli.main()` 翻成 3）。
    副作用：只读目标库；仅 `--with-ingest` 时在 `tmp/` 下建临时库并跑完删除。
    """
    from stockgroup.cli.bench import run_bench

    return run_bench(args)


def cmd_k1(args: argparse.Namespace) -> int:
    """`k1`：关卡 1 的八条数据入库判据，逐条现算再判线。

    功能：转调 `cli/k1.py::run_k1`。八条判据（K1-1 逐只行数与日期集合双向 /
        K1-2 总行数 / K1-3 重复组 / K1-4 交易日覆盖双向 / K1-5 灌库幂等 /
        K1-6 锚点 2026-12-04 与失效余量 / K1-7 耗时与库体积 / K1-8 抽样逐根
        比五列 + 全库值哨兵）全部从源目录与目标库现算。与 `bench` 的区别：
        `bench` 判的是「库本身的性能与迁移边界」，`k1` 判的是「CSV 与库是否
        逐根对得上」。函数体不放本文件，因为本文件行数已远超
        `docs/规范/代码编写规范_20261204.md:495` 给 Python 单文件的 600 行建议值
        （该值为软指标，超限须在回执写明理由）。
    参数：
        args: 含 `db`（可选库路径）、`src`（可选源目录）、`json_output`、
            `no_ingest`（是否跳过灌库实测）。
    返回：进程退出码，0 无 FAIL；2 任一 FAIL；3 库、源目录或 `bar` 表缺失。
    异常：
        `DataMissingError`: 库文件、源目录或 `bar` 表不在（`cli.main()` 翻成 3）。
    副作用：只读目标库与源目录；未给 `--no-ingest` 时在 `tmp/` 下建临时库
        连灌两遍后删除，**不在生产库上重灌**。
    """
    from stockgroup.cli.k1 import run_k1

    return run_k1(args)


def cmd_switches(args: argparse.Namespace) -> int:
    """`switches`：模块开关状态出口（契约命令 14）。

    功能：转调 `cli/switches.py::run_switches`，把 `config.switch_report()`
        一次读取的结果按文本或 `--json` 形态打出。本命令纯只读，不改任何文件或库。
    参数：
        args: 含 `json_output`（是否输出 JSON）。
    返回：进程退出码，0 正常；2 配置非法（ContractError）。
    异常：无（配置非法已在 `run_switches` 内转成退出码 2）。
    副作用：只读项目根 `switches.json`。
    """
    from stockgroup.cli.switches import run_switches

    return run_switches(args)


def cmd_build_hub(args: argparse.Namespace) -> int:
    """`build-hub`：自产派生层数据（设计 §1.2）。

    功能：转调 `stockgroup.data.hubbuild.run_build`（守卫、上游校验、调度、
        落盘与摘要输出都在该模块内）；本函数只做薄转发，不重复任何逻辑。
    参数：
        args: 含 `as_of`（date）、`out`、`src`、`only`、`skip`、`workers`、
            `json_output`。
    返回：进程退出码，成功 0；失败由 `cli` 层按异常类型映射 1/2/3。
    异常：无（项目异常原样上抛，由 `cli` 层统一处置）。
    副作用：写 `--out` 指向的目录（默认 data/hub）；`--src` 只读。
    """
    from stockgroup.data.hubbuild import run_build

    return run_build(args)


def cmd_ui(args: argparse.Namespace) -> int:
    """`ui`：起本机看板服务（契约命令 13）。

    功能：转调 `stockgroup.ui.server.main(port=..., quiet=...)`，不另写启动逻辑；
        端口占用等 OSError 在 stderr 打印可读原因并退 2（契约 §13.6）。
    参数：
        args: 含 `port`（监听端口，默认 8765，0=系统分配）与 `quiet`（关闭访问日志）。
    返回：进程退出码，0 正常结束；2 端口占用或无法绑定。
    异常：无（OSError 已捕获；ctrl+c 由 ui.server.main 内部处理）。
    副作用：监听 127.0.0.1 端口直到被中断。
    """
    from stockgroup.ui.server import main as ui_main

    try:
        return ui_main(port=args.port, quiet=args.quiet)
    except OSError as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        print("提示：换一个端口试试，如 --port 8766", file=sys.stderr)
        return 2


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
        return _emit_collect_failure(args, "usage_error", str(err), 1, extra=None)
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


def _collect_legacy(args: argparse.Namespace) -> int:
    """collect=legacy 主流程：不抓数、不写抓数落盘目录，直接把旧源灌库。

    功能：
        从只读区 `config.TRADE_DATA_DIR` 读已有的 K 线 CSV，经
        `store.ingest_all` 灌入 `bar` 表；不调用 `fetch.collect_all`、
        不触碰 `config.COLLECT_OUT_DIR`（`--out` 在 legacy 下不生效）。
        输出按 JSON 键集与三行文本给出与程序采集同构的结果，并带 `legacy=true`。

    参数：
        args: `collect` 命名空间（用 `as_of`、`db`、`json_output`）。

    返回：
        进程退出码：0 成功；2 灌库有坏行。

    异常：
        `DataMissingError`: 旧源目录缺 daily/etf/index 子目录、目标库未初始化。
        `GateFailure`: 缺必需表等由 `db`/`_require_bar_table` 透传。

    副作用：
        写 `bar` 表；不建 `COLLECT_OUT_DIR`、不写任何 CSV；向标准输出打印。
    """
    source_root = config.TRADE_DATA_DIR
    db_path = Path(args.db) if args.db else config.DB_PATH
    started = time.monotonic()
    conn = db.connect(db_path)
    try:
        _require_bar_table(conn, db_path)
        with _source_root(source_root):
            stat = store.ingest_all(conn)
    finally:
        conn.close()
    elapsed = time.monotonic() - started

    if stat.bad:
        return _emit_collect_failure(
            args,
            "gate_failure",
            f"灌库有 {stat.bad} 行解析失败被跳过",
            2,
            extra={"bad_rows": stat.bad},
        )

    payload = {
        "ok": True,
        "exit_code": 0,
        "as_of": args.as_of.isoformat() if args.as_of is not None else None,
        "generated_at": _now_iso_text(),
        "elapsed_sec": round(elapsed, 1),
        "fetch_sec": 0.0,
        "stocks": 0,
        "etf": 0,
        "index": 0,
        "fail": 0,
        "wind_got": 0,
        "tencent_fallback": 0,
        "suspended": {"count": 0, "codes": []},
        "gaps": {"count": 0, "codes": []},
        "rows_inserted": stat.rows,
        "bad_rows": 0,
        "files": 0,
        "first_day": "",
        "last_day": "",
        "db": str(db_path),
        "db_size_mb": _db_size_mb(db_path),
        "out_dir": str(source_root),
        "legacy": True,
    }
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        as_of_text = args.as_of.isoformat() if args.as_of is not None else "-"
        print(f"[collect] legacy as_of={as_of_text}")
        print(f"[collect] snapshot skipped source={source_root}")
        print(
            f"[collect] rows={stat.rows} inserted, elapsed={elapsed:.2f}s, "
            f"db={_db_size_mb(db_path):.1f}MB"
        )
    return 0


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

    # collect=legacy：不调 fetch.collect_all、不写 COLLECT_OUT_DIR，只灌旧源目录
    if config.source_of("collect") == "legacy":
        return _collect_legacy(args)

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
            extra={
                "fail": stat.fail,
                "elapsed_sec": round(time.monotonic() - started, 1),
            },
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
