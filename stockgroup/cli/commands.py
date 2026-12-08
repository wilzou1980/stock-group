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
        过程日志一律走标准错误——混在一起会让调用方解析不到。

    参数：
        args: 含 `as_of`（已归一化的 date）、`workers`、`out`、`db`、`json_output`。

    返回：
        进程退出码：0 全部成功；2 有证券抓取失败（`fail > 0`）；
        3 数据源不可用（universe 不存在、目标库未初始化）。

    异常：
        `UsageError`: `--workers` 超出 2~32；`--out` 落在只读区 `D:\\AI文档\\BOT`。
        `DataMissingError`: universe 源不存在，或目标库缺 `bar` 表。

    副作用：
        创建 `--out` 目录与 CSV 文件；写 `bar` 表；打印日志。
    """
    if args.workers < 2 or args.workers > 32:
        raise UsageError(f"collect 的 --workers 只能是 2~32，收到 {args.workers}")

    out_dir = Path(args.out) if args.out else config.COLLECT_OUT_DIR
    # 写入权红线：只读区一律拒写，在 mkdir 之前拦下，绝不靠 ACL 碰巧挡住
    _reject_readonly_out(out_dir)
    db_path = Path(args.db) if args.db else config.DB_PATH

    started = time.monotonic()
    stat = fetch.collect_all(out_dir, workers=args.workers)
    fetch_elapsed = time.monotonic() - started

    conn = db.connect(db_path)
    try:
        _require_bar_table(conn, db_path)
        with _source_root(out_dir):
            ingest_stat = store.ingest_since(conn, stat.first_day, rebuild_from=None)
    finally:
        conn.close()
    elapsed = time.monotonic() - started

    payload = {
        "as_of": stat.last_day,
        "generated_at": _now_text(),
        "elapsed_sec": round(elapsed, 1),
        "fetch_sec": round(fetch_elapsed, 1),
        "stocks": stat.stocks,
        "etf": stat.etf,
        "index": stat.index,
        "fail": stat.fail,
        "wind_got": stat.wind_got,
        "tencent_fallback": stat.tencent_fallback,
        "suspended": stat.suspended,
        "gaps": stat.gaps,
        "rows_inserted": ingest_stat.rows,
        "bad_rows": ingest_stat.bad,
        "db": str(db_path),
        "out_dir": str(out_dir),
    }
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(
            f"[collect] as_of={stat.last_day} stocks={stat.stocks} "
            f"etf={stat.etf} index={stat.index} fail={stat.fail}",
            file=sys.stderr,
        )
        print(
            f"[collect] snapshot wind={stat.wind_got} tencent={stat.tencent_fallback} "
            f"suspended={len(stat.suspended)} gaps={len(stat.gaps)}",
            file=sys.stderr,
        )
        print(
            f"[collect] rows={ingest_stat.rows} inserted, elapsed={elapsed:.2f}s, "
            f"db={_db_size_mb(db_path):.1f}MB, out={out_dir}",
            file=sys.stderr,
        )
    if stat.fail:
        print(f"[collect] fail={stat.fail} 只抓取失败（退出码 2）", file=sys.stderr)
        return 2
    return 0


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


def _now_text() -> str:
    """取当前本地时间，格式化成 `YYYY-MM-DD HH:MM:SS`。

    功能：
        `--json` 里的 `generated_at` 与 `meta.json` 同形（本地时间字符串），
        便于人读；库内时间列一律 UTC，这一处只用于展示元数据。

    参数：无。

    返回：
        形如 `2026-12-06 21:30:00` 的字符串。

    异常：无。

    副作用：无。
    """
    return time.strftime("%Y-%m-%d %H:%M:%S")
