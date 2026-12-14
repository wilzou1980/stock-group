"""`k1` 命令的库侧读取：把 `bar` 表读成可与源比对的两份索引。

功能：
    与 `k1_source.py` 对称的库侧视图：每只证券的行数与交易日集合、全库
    交易日直方图、总行数。判据一律从这些现算值出发，本模块不含任何
    「某天应该是多少行」的常量——那是判据层（`k1_checks.py`）的事。

    两条约束：

    1. **只读打开**。一律用 SQLite URI 的 `mode=ro`，不走 `db.connect()`：
       后者会建父目录并设 `journal_mode=WAL`，两者都是写操作，会把「自证
       只读」变成「先改了库再自证」。`bench.py` 的 `_open_readonly` 是同一条
       理由，但那份实现属开发经理的文件（C-01），我用自己这一份。
    2. **时间戳列不进内存**。`(code, kind, trade_date)` 一条 SQL 扫完再在
       Python 里分桶，比逐只查 4,617 次快一个量级（实测 1.45 s vs 3.6 s 的反向
       组合：逐只查是真慢的那一侧）。日期同样先映射成整数 id，与源侧共用一套
       字典，比对就成了集合运算。

参数：无。
返回：无。
异常：见各函数。
副作用：只读目标库，绝不写。

依据：`docs/运维/替换顺序表_20261208.md` §3.1 K1-1~K1-4 与 §3.1.1。
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stockgroup.cli.k1_source import SourceIndex
from stockgroup.errors import DataMissingError

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from pathlib import Path

# 一 MB 的字节数；判据线用的是 MB，故换算常数具名
BYTES_PER_MB = 1024 * 1024

# 旁文件后缀：`-wal` 计入体积，`-shm` 不计（它与库大小无关，本机恒 32768 B）
_WAL_SUFFIX = "-wal"


@dataclass
class DbIndex:
    """库侧索引：每只证券的行数与交易日集合、全库交易日集合。

    功能：
        K1-1/K1-2/K1-3/K1-4 的共同输入。四份判据共用一次扫描结果，避免各扫
        一遍全表（每遍 3 s 起）。

    参数：
        row_counts: `(kind, code)` → 库内行数。
        date_ids: `(kind, code)` → 库内交易日 id 集合。
        day_ids: 全库 `DISTINCT trade_date` 的 id 集合。
        total_rows: 库内 `bar` 总行数。

    返回：无。
    异常：无。
    副作用：无。
    """

    row_counts: dict[tuple[str, str], int]
    date_ids: dict[tuple[str, str], frozenset[int]]
    day_ids: frozenset[int]
    total_rows: int


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """以 `mode=ro` 打开目标库，绝不触发写事务。

    功能：
        只读连接是判据自证的前提：K1-1~K1-8 里有六条只读目标库，只有 K1-5
        会灌库且灌的是临时库。用只读 URI 从机制上排除「判据自己改了库」的
        可能，比事后声明可靠。

    参数：
        db_path: 库文件路径（调用方已确认存在）。

    返回：
        只读连接，`row_factory` 设为 `sqlite3.Row`。

    异常：
        `sqlite3.OperationalError`: 无法以只读方式打开时抛出。

    副作用：只读打开一个文件描述符。
    """
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def require_bar_table(conn: sqlite3.Connection, db_path: Path) -> None:
    """确认库内已有 `bar` 表，没有就按「数据没到」报。

    功能：
        没跑过 `init` 的库连 `bar` 都没有，此时八条判据全无意义。直接退 3
        （`DataMissingError`）比让每条判据各自抛 `no such table` 清楚——
        退出码 3 与 2 的区别就是「数据没到」与「数据在但不对」。

    参数：
        conn: 只读连接。
        db_path: 库路径，仅用于错误消息。

    返回：无。

    异常：
        `DataMissingError`: 库内没有 `bar` 表。

    副作用：只读 `sqlite_master`。
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bar'"
    ).fetchone()
    if row is None:
        raise DataMissingError(f"库内没有 bar 表：{db_path}，请先执行 init 并灌入行情")


def load_db_index(conn: sqlite3.Connection, index: SourceIndex) -> DbIndex:
    """一次扫全表，产出库侧索引，并把库内日期并入源侧的 id 字典。

    功能：
        日期 id 由 `index.intern()` 统一分配，源与库共用同一套字典，比对才能
        退化成集合运算。库内可能出现源里没有的日期（例如库比源旧、窗口滑出的
        那几天），它们会在这一步被分配新 id——这正是 K1-4 要抓的「多余」。

    参数：
        conn: 只读连接。
        index: 源侧索引，用于共享日期 id 字典。

    返回：
        库侧索引。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读 `bar` 表；改 `index` 的日期字典（追加库独有日期）。
    """
    counts: dict[tuple[str, str], int] = {}
    days: dict[tuple[str, str], set[int]] = {}
    all_days: set[int] = set()
    total = 0
    for row in conn.execute("SELECT code, kind, trade_date FROM bar"):
        key = (str(row["kind"]), str(row["code"]))
        day_id = index.intern(str(row["trade_date"]))
        counts[key] = counts.get(key, 0) + 1
        days.setdefault(key, set()).add(day_id)
        all_days.add(day_id)
        total += 1
    return DbIndex(
        row_counts=counts,
        date_ids={key: frozenset(value) for key, value in days.items()},
        day_ids=frozenset(all_days),
        total_rows=total,
    )


def db_size_mb(db_path: Path) -> float:
    """量「主库 + `-wal`」的兆字节数，不计 `-shm`。

    功能：
        只算主库会在 WAL 尚未 checkpoint 时低估体积；`-shm` 是共享内存里的页
        索引（每次打开都重建、与数据量无关），算进去等于给每台机器加一个固定
        噪声，不是数据体积。与 `bench` B-1a 同口径，K1-7 照此判。

    参数：
        db_path: 库文件路径（调用方保证存在）。

    返回：
        兆字节数，保留一位小数。

    异常：
        `OSError`: 文件读不了时抛出。

    副作用：只读文件元数据。
    """
    total = os.path.getsize(db_path)
    wal = db_path.with_name(db_path.name + _WAL_SUFFIX)
    if wal.is_file():
        total += os.path.getsize(wal)
    return round(total / BYTES_PER_MB, 1)
