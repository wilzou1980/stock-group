"""`bench` 命令实现：性能与迁移边界自证（契约命令 11）。

功能：
    九项判据 B-1a/B-1b/B-2~B-8 逐项从目标库**现算**再判线，输出
    `PASS`/`FAIL`/`SKIP` 三态。任何一条 `FAIL` → 退出码 `2`；全部 `PASS` 或
    `SKIP` → `0`。

    **双库**（用户 2026-12-12 拍板「拆两个库，各判各的，同时单库判据放宽到
    800 MB」）：B-1a 量 `--db` 指向的行情层库，B-1b 量 `--hub-db` 指向的派生层库，
    两者口径相同（主库 + `-wal`，不含 `-shm`）。B-3~B-6 与 B-7 查行情层库，
    B-8 查派生层库。派生层库不存在时，依赖它的 B-1b 与 B-8 记 `SKIP`（不是
    `FAIL`）——「库还没建」与「性能不达标」是两回事，处置完全不同。

    三条共同前提（`cli-contracts.md:781-785`，缺一即实现错误）：
    1. 所有判据从库现算，本文不出现任何具体日期、行数、码数常量——契约里的
       「实测基线」只是给人对照的记录，不是断言预期；
    2. 默认**全程只读**：连接一律走 SQLite URI 的 `mode=ro`，不开写事务、
       不建目录、不动 `-wal`。`bench` 不进 `run`，也不被 UI 定时调，没有写库理由；
    3. 灌库耗时默认 `SKIP`；只有显式 `--with-ingest` 才在临时库上真测，跑完删除，
       **绝不在生产库 `data/stockgroup.db` 上重灌**。

参数：
    各函数收 `argparse.Namespace` 或显式参数，见各函数说明。命令行参数见契约
    `[--with-ingest] [--db <行情层库>] [--hub-db <派生层库>] [--json]`。

返回：
    `run_bench()` 返回进程退出码；其余函数返回 `CheckResult` 或中间值。

异常：
    `DataMissingError`：行情层库文件不存在、`bar` 表不存在。
    其余项目异常由 `main()` 统一翻成退出码。

副作用：
    只读两个目标库；只在 `--with-ingest` 时于 `tmp/` 下建一个临时库并在跑完删除。

依据：`contracts/cli-contracts.md` 命令 11 全节（双库前提 + 九项判据表）。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli.schema import _display_path
from stockgroup.data import db, store
from stockgroup.errors import DataMissingError

# 判据线（契约 B-1a~B-7 逐条给出，属「判线」而非「基线」，不是数据常量）
# 2026-12-12 由 500 放宽到 800：用户拍板「拆两个库，各判各的，同时单库判据放宽到
# 800 MB」。依据是实测——行情层 409.6 MB、派生层 320.8 MB、混装 730.1 MB 早超原线
_MAX_DB_MB = 800.0  # B-1a/B-1b：单库体积上限
_MAX_INGEST_SEC = 180.0  # B-2：全量灌库耗时上限
_MAX_SINGLE_QUERY_SEC = 1.0  # B-7：单只 250 根上限
_MAX_CROSS_QUERY_SEC = 2.0  # B-7：全池截面上限

# B-4 的滚动窗口根数。取自契约正文「days = distinct_trade_date − 640」，
# 是口径公式的一部分，不是某个库的实测行数——改它会改变判据本身
_WINDOW_DAYS = 640

_BYTES_PER_MB = 1024 * 1024
_SINGLE_QUERY_BARS = 250

# 派生层库不存在时的固定提示（契约 `:839` 要求 message 写明「先跑 init 再
# ingest-hub」）。写成常量是为了 B-1b 与 B-8 两处措辞一字不差
_HUB_MISSING_HINT = "派生层库不存在，先跑 `init --db {hub_db}` 再 `ingest-hub`"

# 九项判据的编号（与 `_bench_impl` 返回列表逐位对应）。编号是契约给人看的标签，
# 不是序号——B-1 拆成 B-1a/B-1b 后按顺位编号会与契约错位
_CRITERION_LABELS: tuple[str, ...] = (
    "B-1a",
    "B-1b",
    "B-2",
    "B-3",
    "B-4",
    "B-5",
    "B-6",
    "B-7",
    "B-8",
)

# 三态字面量。SKIP 是独立态：它既不通过也不是失败，退出码不受它影响
_STATE_PASS = "PASS"
_STATE_FAIL = "FAIL"
_STATE_SKIP = "SKIP"

# 控制台降级用的一对字符：U+2212 是数学减号（GBK 编不出），换成 ASCII 连字符。
# 只在写往 stdout/stderr 的出口处替换，文件产物仍用 `report.text.MINUS_SIGN`
_MATH_MINUS = "\u2212"
_ASCII_MINUS = "-"


@dataclass
class CheckResult:
    """单项判据的结果。

    功能：
        一条判据一个实例，承载三态、面向人的说明与机器可读的明细。明细用
        自由字典：B-4 是五元组、B-3 是三元组，硬套统一键会把信息压掉
        （契约 `:1551` 已说明这一点）。

    参数：
        name: 判据名，如 `db_size_mb`。
        state: 三态之一。
        message: 一行中文结论，含实测值与判线。
        detail: 机器可读明细，键随判据而定。
    """

    name: str
    state: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        """是否处于 `PASS` 态。

        功能：只 `PASS` 为真；`SKIP` 与 `FAIL` 都为假。
        参数：无。
        返回：布尔值。
        异常：无。
        副作用：无。
        """
        return self.state == _STATE_PASS


def run_bench(args: argparse.Namespace) -> int:
    """`bench` 的对外入口。

    功能：
        跑完九项判据后按「有 FAIL 即 2」定退出码；`--json` 时标准输出只有
        一行 JSON，人读文本一律改走标准错误（契约附录 D.1）。

    参数：
        args: 含 `db`（行情层库，可选）、`hub_db`（派生层库，可选）、
            `json_output`、`with_ingest`。

    返回：
        0（全部 PASS 或 SKIP）或 2（任一 FAIL）。

    异常：
        `DataMissingError`: 行情层库文件或 `bar` 表不存在（由 `main()` 翻成 3）。

    副作用：
        只读两个目标库；`--with-ingest` 时临时建库并在结束时删除。
    """
    checks = _bench_impl(args)
    payload = _payload(checks)
    lines = _render_lines(checks)
    _print_result(args, lines, payload)
    return int(payload["exit_code"])


def _bench_impl(args: argparse.Namespace) -> list[CheckResult]:
    """逐项跑九条判据。

    功能：
        先一次性把「按日码数直方图」取出来，B-3 与 B-4 共用同一份数据，
        避免两处各扫一遍全表（各 290 万行）。九项里八项查行情层库，
        B-1b 与 B-8 查派生层库；派生层库不存在时这两项记 `SKIP`。

    参数：
        args: 含 `db`（行情层库）、`hub_db`（派生层库）、`with_ingest`。

    返回：
        九条 `CheckResult`，顺序与契约 B-1a/B-1b/B-2~B-8 一致。

    异常：
        `DataMissingError`: 行情层库文件或 `bar` 表不存在。

    副作用：只读两个目标库。
    """
    db_path = _market_db_path(args)
    hub_db_path = _hub_db_path(args)
    if not db_path.is_file():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )

    conn = _open_readonly(db_path)
    try:
        _require_bar_table(conn)
        histogram = _day_histogram(conn)
        checks = [
            _check_db_size(db_path),
            _check_hub_db_size(hub_db_path),
            _check_ingest(args, db_path),
            _check_date_range(conn, histogram),
            _check_sparse_tail(conn, histogram),
            _check_same_code(conn),
            _check_last_day_close(conn),
            _check_query(conn),
        ]
    finally:
        conn.close()
    # B-8 查派生层库，与行情层连接无关，故放在上面那块连接生命周期之外
    checks.append(_check_valuation_percentile(hub_db_path))
    return checks


def _market_db_path(args: argparse.Namespace) -> Path:
    """取行情层库路径。

    功能：
        `--db` 给了就用它，否则用 `config.DB_PATH`。行情层库是 B-3~B-7 的唯一
        数据源，没它整个 `bench` 无法进行。

    参数：
        args: 含 `db`（可能为 None）。

    返回：
        行情层库路径（可能不存在于磁盘）。

    异常：无。
    副作用：无（纯路径解析）。
    """
    raw = getattr(args, "db", None)
    return Path(raw) if raw else config.DB_PATH


def _hub_db_path(args: argparse.Namespace) -> Path:
    """取派生层库路径。

    功能：
        `--hub-db` 给了就用它，否则用 `config.HUB_DB_PATH`。契约 `:839` 明写
        「只给 `--db` 时 `--hub-db` 仍取缺省」——故不能因 `--db` 给了就跳过缺省。

    参数：
        args: 含 `hub_db`（可能为 None）。

    返回：
        派生层库路径（可能不存在于磁盘）。

    异常：无。
    副作用：无（纯路径解析）。
    """
    raw = getattr(args, "hub_db", None)
    return Path(raw) if raw else config.HUB_DB_PATH


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """以 `mode=ro` 打开目标库，绝不触发写事务。

    功能：
        契约要求 `bench` 默认全程只读。不用 `db.connect()`：那个函数会建父目录
        并设 `journal_mode=WAL`，两者都是写操作，会把只读自证变成改库。

    参数：
        db_path: 库文件路径（调用方已确认存在）。

    返回：
        只读连接，`row_factory` 设为 `sqlite3.Row`。

    异常：
        `sqlite3.OperationalError`: 无法以只读方式打开时抛出。

    副作用：只读打开一个文件描述符。
    """
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn


def _require_bar_table(conn: sqlite3.Connection) -> None:
    """确认库内已有 `bar` 表。

    功能：
        没跑过 `init` 的库连 `bar` 都没有，此时八项判据全无意义；直接按
        「数据没到」退出码 3 报，比让每条判据各自抛 `no such table` 清楚。

    参数：
        conn: 只读连接。

    返回：无。

    异常：
        `DataMissingError`: 库内没有 `bar` 表。

    副作用：只读 `sqlite_master`。
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bar'"
    ).fetchone()
    if row is None:
        raise DataMissingError("库内没有 bar 表：请先执行 init 建表并灌入行情")


def _day_histogram(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """取 `kind='daily'` 的「交易日 → 行数」直方图，按行数降序。

    功能：
        契约 B-4 明令口径固定 `kind='daily'`、不许混 `etf`/`index`（两套数各差
        11 只）。降序排列后前 `_WINDOW_DAYS` 个即密集段，其余即稀疏段。

    参数：
        conn: 只读连接。

    返回：
        `[(trade_date, rows), …]`，行数降序；行数相同按日期升序保证稳定。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    rows = conn.execute(
        "SELECT trade_date, COUNT(*) AS n FROM bar WHERE kind = 'daily' "
        "GROUP BY trade_date ORDER BY n DESC, trade_date ASC"
    )
    return [(str(row["trade_date"]), int(row["n"])) for row in rows]


def _split_dense_sparse(
    histogram: list[tuple[str, int]],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """把直方图切成密集段与稀疏段。

    功能：
        契约 B-4 的窗口是 `_WINDOW_DAYS` 根：取行数最多的那些交易日为密集段，
        余下为稀疏段。切分只依赖本库自己的分布，不写死任何码数。

    参数：
        histogram: `_day_histogram()` 的返回值（已按行数降序）。

    返回：
        `(密集段, 稀疏段)` 两个列表。

    异常：无。
    副作用：无（纯函数）。
    """
    return histogram[:_WINDOW_DAYS], histogram[_WINDOW_DAYS:]


def _check_db_size(db_path: Path) -> CheckResult:
    """B-1a：行情层库体积。

    功能：
        `os.path.getsize` 现量主库字节数，并把 `-wal` 一起计入——只算主库会在
        WAL 未 checkpoint 时低估体积。**不计 `-shm`**：那是共享内存里的页索引
        （每次打开都重建、体积与库大小无关，本机实测恒 32768 字节），
        算进去等于给每台机器加一个固定噪声，不是数据体积。

    参数：
        db_path: 行情层库文件路径。

    返回：
        `db_size_mb` 判据结果。

    异常：
        `OSError`: 文件读不了时抛出（调用方已确认存在）。

    副作用：只读文件元数据。
    """
    facts = _db_size_facts(db_path)
    size_mb = facts["db_size_mb"]
    state = _STATE_PASS if size_mb < _MAX_DB_MB else _STATE_FAIL
    return CheckResult(
        name="db_size_mb",
        state=state,
        message=f"{size_mb:.1f} MB < {_MAX_DB_MB:.0f} MB",
        detail={"db": _display_path(db_path), **facts},
    )


def _check_hub_db_size(hub_db_path: Path) -> CheckResult:
    """B-1b：派生层库体积。

    功能：
        与 B-1a 同口径（主库 + `-wal`，不含 `-shm`、`round(x, 1)`），只是目标换成
        `--hub-db`。**库不存在记 `SKIP`**（契约 `:852`）——派生层库还没 `init`
        时体积无从谈起，判 `FAIL` 会把「库没建」误当成「体积超标」。

    参数：
        hub_db_path: 派生层库文件路径（可能不存在）。

    返回：
        `hub_db_size_mb` 判据结果。

    异常：无（文件不存在走 SKIP 分支，不抛）。

    副作用：只读文件元数据。
    """
    if not hub_db_path.is_file():
        return CheckResult(
            name="hub_db_size_mb",
            state=_STATE_SKIP,
            message=_HUB_MISSING_HINT.format(hub_db=_display_path(hub_db_path)),
            detail={"db": _display_path(hub_db_path), "exists": False},
        )
    facts = _db_size_facts(hub_db_path)
    size_mb = facts["db_size_mb"]
    state = _STATE_PASS if size_mb < _MAX_DB_MB else _STATE_FAIL
    return CheckResult(
        name="hub_db_size_mb",
        state=state,
        message=f"{size_mb:.1f} MB < {_MAX_DB_MB:.0f} MB（派生层库）",
        detail={"db": _display_path(hub_db_path), "exists": True, **facts},
    )


def _db_size_facts(db_path: Path) -> dict[str, Any]:
    """量一个库的「主库 + `-wal`」体积。

    功能：
        B-1a 与 B-1b 共用同一套口径，抽出来避免两处各写一遍（口径分叉正是
        12-03 那次「两层混写」事故的成因之一）。**不含 `-shm`**，理由见 B-1a
        的说明；`round(x, 1)` 是契约 `:851` 明写的位数。

    参数：
        db_path: 库文件路径（调用方保证存在）。

    返回：
        `{db_size_mb, main_bytes, wal_bytes}`；`db_size_mb` 已 1 位小数。

    异常：
        `OSError`: 文件读不了时抛出。

    副作用：只读文件元数据。
    """
    main_bytes = os.path.getsize(db_path)
    wal_path = Path(f"{db_path}-wal")
    wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
    return {
        "db_size_mb": round((main_bytes + wal_bytes) / _BYTES_PER_MB, 1),
        "main_bytes": main_bytes,
        "wal_bytes": wal_bytes,
    }


def _check_ingest(args: argparse.Namespace, db_path: Path) -> CheckResult:
    """B-2：全量灌库耗时。

    功能：
        默认记 `SKIP`（契约 `:785` 的固定文案）。给 `--with-ingest` 时，灌库一律
        发生在 `tmp/bench_<pid>.db` 这个**自己新建的临时库**上：建表 → 全量灌入
        → 计时 → 删除主库与两个旁文件。目标库只用于另外七项只读判据，
        **生产库在这条路径上从不被写入**（契约 `:785` 的「绝不在生产库上重灌」）。
        所以在默认库上直接跑 `bench --with-ingest` 是正常用法，不拒绝。

    参数：
        args: 含 `with_ingest`。
        db_path: 本次 `bench` 的只读目标库；仅用于「临时库不得与目标库同路径」的
            兜底校验。

    返回：
        `ingest_elapsed_sec` 判据结果。

    异常：
        `DataMissingError`: `tmp/` 目录建不出来。

    副作用：
        临时建库、写 `bar`、随后删除；只在 `--with-ingest` 时发生。
    """
    if not getattr(args, "with_ingest", False):
        return CheckResult(
            name="ingest_elapsed_sec",
            state=_STATE_SKIP,
            message="未给 --with-ingest；库体积另由 db_size_mb 现量",
            detail={"elapsed_sec": None},
        )
    temp_path = _bench_temp_path()
    # 兜底：临时库若与目标库同路径，灌库就落到了目标库上，直接拒绝执行
    if temp_path.resolve() == db_path.resolve():
        return CheckResult(
            name="ingest_elapsed_sec",
            state=_STATE_FAIL,
            message="临时库路径与目标库相同，拒绝在该库上重灌",
            detail={"elapsed_sec": None, "refused_same_path": True},
        )
    elapsed = _time_full_ingest(temp_path)
    state = _STATE_PASS if elapsed < _MAX_INGEST_SEC else _STATE_FAIL
    return CheckResult(
        name="ingest_elapsed_sec",
        state=state,
        message=f"{elapsed:.2f} s < {_MAX_INGEST_SEC:.0f} s（临时库实测）",
        detail={
            "elapsed_sec": round(elapsed, 2),
            "with_ingest": True,
            "temp_db": _display_path(temp_path),
        },
    )


def _bench_temp_path() -> Path:
    """给出本次灌库实测用的临时库路径。

    功能：
        路径固定为 `config.PROJECT_ROOT/tmp/bench_<pid>.db`，与契约 `:785` 的
        `tmp/bench_<pid>.db` 一致。带 pid 是为了并发跑两个 `bench` 时不撞库。

    参数：无。

    返回：
        临时库的绝对路径（此时文件可能还不存在）。

    异常：无。
    副作用：无（纯路径拼接）。
    """
    return config.PROJECT_ROOT / "tmp" / f"bench_{os.getpid()}.db"


def _time_full_ingest(temp_path: Path) -> float:
    """在指定的临时库上真跑一次全量灌库并计时。

    功能：
        建临时库 → 跑全部迁移建表 → `store.ingest_all` 全量灌入 → 无论成败
        都删掉临时库与 `-wal`/`-shm`。计时只包住 `ingest_all` 那一段，
        建表耗时不混进「灌库耗时」。

    参数：
        temp_path: 临时库路径（由 `_bench_temp_path()` 给出）。

    返回：
        灌库耗时秒数（`time.perf_counter` 现测）。

    异常：
        `DataMissingError`: 临时目录建不出来。
        `MigrationError` / `sqlite3.Error`: 建表或灌库失败时抛出。

    副作用：创建并删除临时库文件及其旁文件。
    """
    try:
        temp_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise DataMissingError(
            f"临时目录建不出来：{_display_path(temp_path.parent)}（{err}）"
        ) from err
    conn = db.connect(temp_path)
    try:
        db.apply_migrations(conn)
        started = time.perf_counter()
        store.ingest_all(conn)
        return time.perf_counter() - started
    finally:
        conn.close()
        for suffix in ("", "-wal", "-shm"):
            side = Path(f"{temp_path}{suffix}")
            if side.is_file():
                side.unlink()


def _read_date_facts(
    conn: sqlite3.Connection, histogram: list[tuple[str, int]]
) -> dict[str, Any]:
    """现算 B-3 需要的四个值与有效截面起点。

    功能：
        daily 的起止日单独查——全表 `MAX` 可能由 `etf`/`index` 给出，两者不等
        就说明 daily 漏了最新一天。有效截面起点取密集段最早的交易日，即第
        `_WINDOW_DAYS` 个密集日的前一个边界。

    参数：
        conn: 只读连接。
        histogram: `kind='daily'` 的按日码数直方图。

    返回：
        含 `min` / `max` / `table_max` / `codes` / `effective_start` 五个键的字典。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    span = conn.execute(
        "SELECT MIN(trade_date) AS lo, MAX(trade_date) AS hi "
        "FROM bar WHERE kind = 'daily'"
    ).fetchone()
    table_max_row = conn.execute("SELECT MAX(trade_date) FROM bar").fetchone()
    codes_row = conn.execute(
        "SELECT COUNT(DISTINCT code) FROM bar WHERE kind = 'daily'"
    ).fetchone()
    dense, _sparse = _split_dense_sparse(histogram)
    return {
        "min": str(span["lo"]) if span and span["lo"] else "",
        "max": str(span["hi"]) if span and span["hi"] else "",
        "table_max": str(table_max_row[0])
        if table_max_row and table_max_row[0]
        else "",
        "codes": int(codes_row[0]),
        "effective_start": min((day for day, _n in dense), default=""),
    }


def _judge_date_range(facts: dict[str, Any]) -> tuple[str, str]:
    """按 B-3 的三条要求判定并给出说明。

    功能：
        三条要求：`MIN` 早于有效截面起点、`MAX(daily)` 等于全表最新交易日、
        daily 码数 > 0。全不满足才 PASS；任一不满足即 FAIL，并把每条不满足的
        原因都列出来（不只报第一条）。

    参数：
        facts: `_read_date_facts()` 的返回值。

    返回：
        `(三态字符串, 说明文本)`。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []
    if not facts["min"] or not facts["max"]:
        problems.append("bar 表内没有 daily 行")
    else:
        if not facts["effective_start"] or facts["min"] >= facts["effective_start"]:
            problems.append(
                f"MIN {facts['min']} 未早于有效截面起点 "
                f"{facts['effective_start'] or '（无密集段）'}"
            )
        if facts["max"] != facts["table_max"]:
            problems.append(
                f"MAX(daily) {facts['max']} ≠ 全表最新交易日 {facts['table_max']}，"
                "daily 漏了最新一天"
            )
    if facts["codes"] <= 0:
        problems.append("daily 码数为 0")
    if problems:
        return _STATE_FAIL, "；".join(problems)
    return (
        _STATE_PASS,
        (
            f"MIN {facts['min']} < 有效截面起点 {facts['effective_start']}；"
            f"MAX {facts['max']} = 库内最新交易日；daily_codes={facts['codes']}"
        ),
    )


def _check_date_range(
    conn: sqlite3.Connection, histogram: list[tuple[str, int]]
) -> CheckResult:
    """B-3：日期范围与 daily 码数。

    功能：
        三个值全现算：`MIN(daily)`、`MAX(daily)`、`COUNT(DISTINCT code)
        WHERE kind='daily'`。判 PASS 需三条同时成立——`MIN` 早于有效截面起点
        （否则说明没有前置稀疏历史，回放窗口的起点算不出来）、`MAX(daily)`
        等于**全表**最新交易日（daily 落后于 etf/index 就是漏了最新一天）、
        `daily_codes > 0`。取值与判线分在两个函数里，避免单函数超 60 行硬线。

    参数：
        conn: 只读连接。
        histogram: `kind='daily'` 的按日码数直方图，只用来求有效截面起点。

    返回：
        `date_range` 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    facts = _read_date_facts(conn, histogram)
    state, message = _judge_date_range(facts)
    return CheckResult(
        name="date_range",
        state=state,
        message=message,
        detail={
            "min_trade_date": facts["min"],
            "max_trade_date": facts["max"],
            "table_max_trade_date": facts["table_max"],
            "daily_codes": facts["codes"],
            "effective_start": facts["effective_start"],
        },
    )


def _check_sparse_tail(
    conn: sqlite3.Connection, histogram: list[tuple[str, int]]
) -> CheckResult:
    """B-4：稀疏段自证。

    功能：
        `days = distinct_trade_date − _WINDOW_DAYS`、`rows` = 稀疏日行和、
        `max_codes_per_day` = 稀疏日最大码数。判 PASS 要两条：切出来的稀疏段
        天数确实等于 `distinct − _WINDOW_DAYS`（证明窗口没切歪），且
        **稀疏段最大码数小于密集段最小码数**（证明稀疏段真的不是全池截面——
        这正是这一项存在的理由）。

    参数：
        conn: 只读连接。
        histogram: `kind='daily'` 的按日码数直方图。

    返回：
        `sparse_tail` 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    distinct = int(
        conn.execute(
            "SELECT COUNT(DISTINCT trade_date) FROM bar WHERE kind = 'daily'"
        ).fetchone()[0]
    )
    facts = _sparse_facts(distinct, histogram)
    state, message = _judge_sparse_tail(facts)
    return CheckResult(
        name="sparse_tail",
        state=state,
        message=message,
        detail={**facts},
    )


def _sparse_facts(distinct: int, histogram: list[tuple[str, int]]) -> dict[str, Any]:
    """现算 B-4 的稀疏段五元组。

    功能：
        `days = distinct − _WINDOW_DAYS`；`rows` = 稀疏日行和；
        `max_codes_per_day` / `min_codes_per_day` = 稀疏日最大/最小码数；
        另取密集段最小码数作对照（稀疏段必须严格小于它，否则说明切分切歪了）。

    参数：
        distinct: 全库 `kind='daily'` 的 distinct 交易日数。
        histogram: `kind='daily'` 的按日码数直方图（行数降序）。

    返回：
        含 `days` / `sparse_days` / `rows` / `max_codes_per_day` /
        `min_codes_per_day` / `dense_min_codes_per_day` / `distinct_trade_date`
        七个键的字典。

    异常：无。
    副作用：无（纯函数）。
    """
    dense, sparse = _split_dense_sparse(histogram)
    return {
        "days": distinct - _WINDOW_DAYS,
        "sparse_days": len(sparse),
        "rows": sum(n for _day, n in sparse),
        "max_codes_per_day": max((n for _day, n in sparse), default=0),
        "min_codes_per_day": min((n for _day, n in sparse), default=0),
        "dense_min_codes_per_day": min((n for _day, n in dense), default=0),
        "distinct_trade_date": distinct,
    }


def _judge_sparse_tail(facts: dict[str, Any]) -> tuple[str, str]:
    """按 B-4 的两条要求判定并给出说明。

    功能：
        两条要求：稀疏段天数确实等于 `distinct − _WINDOW_DAYS`（证明窗口没切歪）、
        稀疏段最大码数**严格小于**密集段最小码数（证明稀疏段真的不是全池截面
        ——这正是这一项存在的理由）。

    参数：
        facts: `_sparse_facts()` 的返回值。

    返回：
        `(三态字符串, 说明文本)`。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []
    if facts["sparse_days"] != facts["days"]:
        problems.append(
            f"稀疏段 {facts['sparse_days']} 天 ≠ distinct−{_WINDOW_DAYS}={facts['days']}"
        )
    if (
        facts["sparse_days"]
        and facts["dense_min_codes_per_day"]
        and facts["max_codes_per_day"] >= facts["dense_min_codes_per_day"]
    ):
        problems.append(
            f"稀疏段最大码数 {facts['max_codes_per_day']} 不小于密集段最小码数 "
            f"{facts['dense_min_codes_per_day']}，稀疏段可能被当成了全池截面"
        )
    if problems:
        return _STATE_FAIL, "；".join(problems)
    return (
        _STATE_PASS,
        (
            f"days={facts['days']}（distinct {facts['distinct_trade_date']} − "
            f"{_WINDOW_DAYS}）、rows={facts['rows']}、"
            f"max_codes_per_day={facts['max_codes_per_day']}"
            f"（< 密集段最小 {facts['dense_min_codes_per_day']}）"
        ),
    )


def _check_same_code(conn: sqlite3.Connection) -> CheckResult:
    """B-5：同码 `index` 与 `daily` 收盘价不相等。

    功能：
        取最新交易日里同码同时存在的 `index` 与 `daily` 行，逐个比收盘价。
        相等就说明 `kind` 没生效、指数被个股覆盖——那会让所有按类取数的
        查询都拿错数据。没有任何同码重叠时判 `FAIL`：证不了 `kind` 生效，
        不能当通过。

    参数：
        conn: 只读连接。

    返回：
        `same_code_check` 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    latest = conn.execute("SELECT MAX(trade_date) FROM bar").fetchone()[0]
    rows = conn.execute(
        "SELECT i.code AS code, i.close_cents AS index_close, "
        "d.close_cents AS daily_close "
        "FROM bar AS i JOIN bar AS d "
        "ON i.code = d.code AND i.trade_date = d.trade_date "
        "WHERE i.kind = 'index' AND d.kind = 'daily' AND i.trade_date = ? "
        "ORDER BY i.code",
        (latest,),
    )
    pairs = [(str(r["code"]), r["index_close"], r["daily_close"]) for r in rows]
    equal = [code for code, left, right in pairs if left == right]
    problems: list[str] = []
    if not pairs:
        problems.append("最新交易日没有同码 index/daily 重叠，无法证明 kind 生效")
    if equal:
        problems.append(f"以下同码两类的收盘价相等，kind 未生效：{','.join(equal)}")
    state = _STATE_FAIL if problems else _STATE_PASS
    shown = "，".join(
        f"{code} index={left} daily={right}" for code, left, right in pairs
    )
    message = "；".join(problems) if problems else f"{shown}（全都不相等）"
    return CheckResult(
        name="same_code_check",
        state=state,
        message=message,
        detail={
            "trade_date": str(latest) if latest else "",
            "pairs": [
                {"code": code, "index_close": left, "daily_close": right}
                for code, left, right in pairs
            ],
        },
    )


def _check_last_day_close(conn: sqlite3.Connection) -> CheckResult:
    """B-6：最新交易日 daily 行数。

    功能：
        最新日 `kind='daily'` 行数须 `> 0` 且 `<=` 全池 daily 码数——差额即当日
        停牌只数，允许为 0（全部正常交易）。两个数都现算，不写死码数。

    参数：
        conn: 只读连接。

    返回：
        `last_day_close` 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    latest = conn.execute("SELECT MAX(trade_date) FROM bar").fetchone()[0]
    rows = int(
        conn.execute(
            "SELECT COUNT(*) FROM bar WHERE kind = 'daily' AND trade_date = ?",
            (latest,),
        ).fetchone()[0]
    )
    codes = int(
        conn.execute(
            "SELECT COUNT(DISTINCT code) FROM bar WHERE kind = 'daily'"
        ).fetchone()[0]
    )
    problems: list[str] = []
    if rows <= 0:
        problems.append("最新交易日 daily 行数为 0")
    if rows > codes:
        problems.append(f"最新日 {rows} 行多于全池 daily 码数 {codes}")
    state = _STATE_FAIL if problems else _STATE_PASS
    message = (
        "；".join(problems)
        if problems
        else f"最新交易日 {latest}：daily {rows} 行 / 全池 {codes} 只，停牌 {codes - rows} 只"
    )
    return CheckResult(
        name="last_day_close",
        state=state,
        message=message,
        detail={
            "trade_date": str(latest) if latest else "",
            "rows": rows,
            "daily_codes": codes,
            "suspended": codes - rows,
        },
    )


def _check_query(conn: sqlite3.Connection) -> CheckResult:
    """B-7：查询耗时。

    功能：
        两条查询各用 `time.perf_counter()` 现测：单只取 `_SINGLE_QUERY_BARS` 根
        与最新交易日全截面。单只代码从库内按 code 升序取第一只，不写死。

    参数：
        conn: 只读连接。

    返回：
        `query` 判据结果。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    facts = _measure_queries(conn)
    state, message = _judge_queries(facts)
    return CheckResult(
        name="query",
        state=state,
        message=message,
        detail={**facts},
    )


def _measure_queries(conn: sqlite3.Connection) -> dict[str, Any]:
    """现测 B-7 的两条查询耗时。

    功能：
        单只取 `_SINGLE_QUERY_BARS` 根、最新交易日全截面，各用
        `time.perf_counter()` 包住**只包含查询本身**的一段。单只代码从库内按
        code 升序取第一只，不写死任何码。

    参数：
        conn: 只读连接。

    返回：
        含 `single_code` / `single_bars` / `single_sec` / `cross_rows` /
        `cross_sec` 五个键的字典。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表。
    """
    code_row = conn.execute(
        "SELECT code FROM bar WHERE kind = 'daily' ORDER BY code LIMIT 1"
    ).fetchone()
    code = str(code_row["code"]) if code_row else ""
    latest = conn.execute("SELECT MAX(trade_date) FROM bar").fetchone()[0]

    single_started = time.perf_counter()
    single_rows = conn.execute(
        "SELECT close_cents, vol FROM bar WHERE kind = 'daily' AND code = ? "
        "ORDER BY trade_date DESC LIMIT ?",
        (code, _SINGLE_QUERY_BARS),
    ).fetchall()
    single_sec = time.perf_counter() - single_started

    cross_started = time.perf_counter()
    cross_rows = conn.execute(
        "SELECT code, close_cents, vol FROM bar WHERE kind = 'daily' AND trade_date = ?",
        (latest,),
    ).fetchall()
    cross_sec = time.perf_counter() - cross_started

    return {
        "single_code": code,
        "single_bars": len(single_rows),
        "single_sec": round(single_sec, 4),
        "cross_rows": len(cross_rows),
        "cross_sec": round(cross_sec, 4),
    }


def _judge_queries(facts: dict[str, Any]) -> tuple[str, str]:
    """按 B-7 的两条判线判定并给出说明。

    功能：
        单只 250 根须 `< _MAX_SINGLE_QUERY_SEC`、全截面须
        `< _MAX_CROSS_QUERY_SEC`；查询返回空也算 FAIL（空结果跑得快不算达标）。

    参数：
        facts: `_measure_queries()` 的返回值。

    返回：
        `(三态字符串, 说明文本)`。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []
    if not facts["single_bars"]:
        problems.append(
            f"单只 {facts['single_code'] or '（无 daily 码）'} 取不到 {_SINGLE_QUERY_BARS} 根"
        )
    elif facts["single_sec"] >= _MAX_SINGLE_QUERY_SEC:
        problems.append(
            f"单只 {facts['single_sec']:.4f}s ≥ {_MAX_SINGLE_QUERY_SEC:.0f}s"
        )
    if not facts["cross_rows"]:
        problems.append("最新交易日全截面查询无结果")
    elif facts["cross_sec"] >= _MAX_CROSS_QUERY_SEC:
        problems.append(
            f"全截面 {facts['cross_sec']:.4f}s ≥ {_MAX_CROSS_QUERY_SEC:.0f}s"
        )
    if problems:
        return _STATE_FAIL, "；".join(problems)
    return (
        _STATE_PASS,
        (
            f"单只 {facts['single_code']} {facts['single_bars']} 根 "
            f"{facts['single_sec']:.4f}s < {_MAX_SINGLE_QUERY_SEC:.0f}s；"
            f"全截面 {facts['cross_rows']} 只 {facts['cross_sec']:.4f}s < "
            f"{_MAX_CROSS_QUERY_SEC:.0f}s"
        ),
    )


def _check_valuation_percentile(hub_db_path: Path) -> CheckResult:
    """B-8：派生层库 `valuation_percentile` 的 `distinct_as_of` 天数。

    功能：
        三态分得很细（契约 `:859` 与 `:889`）：派生层库不存在 → `SKIP`（点名
        「先跑 `init` 再 `ingest-hub`」）；库在但表不存在 → `SKIP`（点名缺哪几条
        迁移）；表在但 `distinct_as_of=0` → `FAIL`（表建了没灌数，属数据问题）。
        前两种是「还没建」，判 `FAIL` 会让「迁移没跑」看着像「性能不达标」。

    参数：
        hub_db_path: 派生层库文件路径（可能不存在）。

    返回：
        `valuation_percentile` 判据结果。

    异常：
        `sqlite3.Error`: 连接或查询失败时抛出。

    副作用：只读派生层库的 `sqlite_master` 与目标表。
    """
    if not hub_db_path.is_file():
        return CheckResult(
            name="valuation_percentile",
            state=_STATE_SKIP,
            message=_HUB_MISSING_HINT.format(hub_db=_display_path(hub_db_path)),
            detail={"hub_exists": False, "table_exists": False},
        )

    table_exists, days, missing = _hub_percentile_state(hub_db_path)
    if not table_exists:
        return CheckResult(
            name="valuation_percentile",
            state=_STATE_SKIP,
            message=(
                "表不存在，跳过（不是性能问题）；缺的迁移："
                + (
                    "、".join(missing)
                    if missing
                    else "（未能比对出，见 schema_version）"
                )
            ),
            detail={
                "hub_exists": True,
                "table_exists": False,
                "missing_migrations": missing,
            },
        )

    state = _STATE_PASS if days > 0 else _STATE_FAIL
    message = (
        f"distinct_as_of={days} 天 > 0"
        if days > 0
        else "表已建但 distinct_as_of 为 0 天，分位不可用"
    )
    return CheckResult(
        name="valuation_percentile",
        state=state,
        message=message,
        detail={"hub_exists": True, "table_exists": True, "distinct_as_of": days},
    )


def _hub_percentile_state(hub_db_path: Path) -> tuple[bool, int, list[str]]:
    """查派生层库的 `valuation_percentile` 表状态。

    功能：
        B-8 需要三个事实：表在不在、在的话有几个 `as_of`、不在的话缺哪几条迁移。
        抽成独立函数是因为 B-8 本身要做三态分支，把查询塞进去会超出单函数 60 行
        的硬约束（规范 `:495`）。

    参数：
        hub_db_path: 派生层库文件路径（调用方保证存在）。

    返回：
        `(table_exists, distinct_as_of, missing_migrations)`；表不存在时天数为 0。

    异常：
        `sqlite3.Error`: 连接或查询失败时抛出。

    副作用：只读 `sqlite_master` 与目标表。
    """
    conn = _open_readonly(hub_db_path)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'valuation_percentile'"
        ).fetchone()
        if exists is None:
            return False, 0, _missing_migrations(conn)
        days = int(
            conn.execute(
                "SELECT COUNT(DISTINCT as_of) FROM valuation_percentile"
            ).fetchone()[0]
        )
        return True, days, []
    finally:
        conn.close()


def _missing_migrations(conn: sqlite3.Connection) -> list[str]:
    """列出仓库里有、但目标库 `schema_version` 里没有登记的迁移文件名。

    功能：
        B-8 只在表不存在时才调本函数，用来把「缺哪几条迁移」点出来。比对基准是
        `config.MIGRATIONS_DIR` 下的全部 `.sql` 与库内登记的最大版本号——
        用「比最大版号大」而不是「逐个查 version」，因为迁移是按序号串行执行的，
        中间不可能有洞。

    参数：
        conn: 只读连接。

    返回：
        缺失的迁移文件名列表（按文件名升序）；目录不存在时返回空列表。

    异常：无。库内 `schema_version` 不存在时按「全缺」处理。

    副作用：只读文件系统与 `schema_version` 表。
    """
    directory = config.MIGRATIONS_DIR
    if not directory.is_dir():
        return []
    registered = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    applied_max = 0
    if registered is not None:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        applied_max = int(row[0]) if row and row[0] is not None else 0
    missing: list[str] = []
    for sql_path in sorted(directory.glob("*.sql"), key=lambda item: item.name):
        prefix = sql_path.name.split("_", 1)[0]
        if prefix.isdigit() and int(prefix) > applied_max:
            missing.append(sql_path.name)
    return missing


def _render_lines(checks: list[CheckResult]) -> list[str]:
    """把人读输出装配成逐行文本。

    功能：
        一行一条判据，格式固定为 `[bench] B-<n> <name>: <STATE> — <message>`。
        编号取 `_CRITERION_LABELS`——B-1 拆成 B-1a/B-1b 后按列表位置生成
        编号会与契约标签错位（第 2 项会被叫成 B-2，而契约里它是 B-1b）。

        **出串时把 U+2212 降级成 ASCII `-`**：本机控制台是 GBK，写不出 U+2212，
        原样打印会在 `print()` 处抛 `UnicodeEncodeError` 整条命令崩掉
        （缺陷单 `缺陷单_20261212_bench编码.md` §二）。降级必须在这一层做，
        而不是靠入口的 `errors="replace"`：替换符在 GBK 下是 `?`、在 UTF-8 下
        U+2212 仍能编出来，两次输出就不同字节了，A-03 会挂。
        报告层 `report/text.py` 的 `MINUS_SIGN` 不动——文件产物需要 U+2212 对齐。

    参数：
        checks: 九条判据结果。

    返回：
        文本行列表，其中的减号一律是 ASCII `-`。

    异常：无。
    副作用：无（纯函数）。
    """
    return [
        _console_safe(f"[bench] {label} {check.name}: {check.state} — {check.message}")
        for label, check in zip(_CRITERION_LABELS, checks, strict=True)
    ]


def _console_safe(text: str) -> str:
    """把一段文本里的 U+2212（数学减号）换成 ASCII `-`，供控制台输出。

    功能：
        GBK 编不出 U+2212，任何写往 stdout/stderr 的字符串在出口前都得过一遍。
        只换这一个字符：别的字符 GBK 都能编，换多了会改动正常文案。

    参数：
        text: 待输出的文本。

    返回：
        减号已降级的文本。

    异常：无。
    副作用：无（纯函数）。
    """
    return text.replace(_MATH_MINUS, _ASCII_MINUS)


def _payload(checks: list[CheckResult]) -> dict[str, Any]:
    """组装 `--json` 载荷与退出码。

    功能：
        字段照契约 D.5.2 命令 11（双库改造后）：`checks` / `db_size_mb` /
        `hub_db_size_mb` / `ingest_sec`。`checks[]` 元素固定三键
        `{name, pass, detail}`——`pass` 只在 `PASS` 态为真，`SKIP` 与 `FAIL` 都为假；
        三态另以 `detail.state` 显式给出，因为 `pass` 的布尔值分不出这两种假。
        `ok` 与退出码同向：有 `FAIL` 即 `ok:false`、退 `2`；`SKIP` 不影响退出码。

    参数：
        checks: 九条判据结果。

    返回：
        可直接 `json.dumps` 的字典，含 `exit_code`。

    异常：无。
    副作用：无（纯函数）。
    """
    has_fail = any(check.state == _STATE_FAIL for check in checks)
    by_name = {check.name: check for check in checks}
    db_size = float(by_name["db_size_mb"].detail.get("db_size_mb") or 0.0)
    # 派生层库不存在时 B-1b 是 SKIP、detail 里没有 db_size_mb，此处如实给 null：
    # 0.0 会被读成「派生层库是空的」，与「库还没建」是两回事
    hub_size = by_name["hub_db_size_mb"].detail.get("db_size_mb")
    ingest_sec = by_name["ingest_elapsed_sec"].detail.get("elapsed_sec")
    payload: dict[str, Any] = {
        "ok": not has_fail,
        "exit_code": 2 if has_fail else 0,
        "db_size_mb": db_size,
        "hub_db_size_mb": None if hub_size is None else float(hub_size),
        # 未给 --with-ingest 时为 null：SKIP 不等于「测得 0 秒」
        "ingest_sec": None if ingest_sec is None else float(ingest_sec),
        "summary": _state_summary(checks),
        "checks": [
            {
                "name": check.name,
                "pass": check.passed,
                "detail": {
                    "state": check.state,
                    "message": check.message,
                    **check.detail,
                },
            }
            for check in checks
        ],
    }
    if has_fail:
        failed = [check.name for check in checks if check.state == _STATE_FAIL]
        payload["code"] = "gate_failure"
        payload["message"] = "以下判据 FAIL：" + "、".join(failed)
    return payload


def _state_summary(checks: list[CheckResult]) -> dict[str, int]:
    """统计三态各有多少条。

    功能：
        回执与 `--json` 都要报「几 PASS 几 SKIP 几 FAIL」，只算一次避免两处
        各数一遍。

    参数：
        checks: 八条判据结果。

    返回：
        `{"pass": n, "fail": n, "skip": n, "total": n}`。

    异常：无。
    副作用：无（纯函数）。
    """
    return {
        "pass": sum(1 for check in checks if check.state == _STATE_PASS),
        "fail": sum(1 for check in checks if check.state == _STATE_FAIL),
        "skip": sum(1 for check in checks if check.state == _STATE_SKIP),
        "total": len(checks),
    }


def _print_result(
    args: argparse.Namespace, lines: list[str], payload: dict[str, Any]
) -> None:
    """按 `--json` 与否写出结果。

    功能：
        `--json` 时标准输出只有一行 JSON，人读行一律改写标准错误（附录 D.1）；
        否则人读行走标准输出。

    参数：
        args: 含 `json_output`。
        lines: 人读输出行。
        payload: `--json` 载荷。

    返回：无。

    异常：无。

    副作用：向标准输出/标准错误写文本。
    """
    if getattr(args, "json_output", False):
        for line in lines:
            print(_console_safe(line), file=sys.stderr)
        # 载荷里的 `checks[].detail.message` 与 lines 同源，同样带 U+2212，
        # GBK 控制台写这一整串也会抛 UnicodeEncodeError——降级后再序列化
        print(_console_safe(json.dumps(payload, ensure_ascii=False)))
        return
    for line in lines:
        print(_console_safe(line))
    summary = payload["summary"]
    print(
        _console_safe(
            f"[bench] RESULT: {payload['ok'] and 'OK' or 'FAILED'} — "
            f"PASS {summary['pass']} / SKIP {summary['skip']} / FAIL {summary['fail']}"
            f" of {summary['total']}"
        )
    )
