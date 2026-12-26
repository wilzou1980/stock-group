"""`k1` 命令的灌库环节：幂等（K1-5）与性能（K1-7）都靠它真跑一次全量灌库。

功能：
    K1-5（同一源连跑两次 `ingest --all`，两次行数相同、重复组仍为 0）与
    K1-7（耗时 < 180 s、库 < 500 MB）都必须**真的灌一次库**才有数。两条判据
    复用同一次实测：第一次灌库的耗时就 K1-7 的耗时数，第二次只为验幂等。
    分成两次探测要跑三遍全量灌库（六分钟以上），且三次读到的可能不是同一份源。

    两条安全前提：
    1. **绝不在生产库上重灌**。实测一律发生在
       `tmp/k1_<pid>_<uuid>/probe.db` 这个临时库里，跑完连目录一起删。
       K1-1~K1-4 读的 `--db` 全程只读。
    2. **源目录不可覆盖时如实说**。`store.ingest_all()` 读的是
       `config.TRADE_DATA_DIR` 常量、不接受覆盖，而 `store.py` 的创建者是开发
       经理（C-01），我不改它。故探测期间临时把该常量切到缺省源
       `config.trade_data_root()`（ingest=program 时是本仓 `data/collect`，
       legacy 时仍为只读区），`finally` 里还原；`--src` 与缺省源不同时，
       K1-5/K1-7 仍只能如实报「无法在被覆盖的源上实测」，不能假装验过。

参数：无。
返回：无。
异常：见各函数。
副作用：建临时库、写 `bar`、随后删除。

依据：`docs/运维/替换顺序表_20261208.md` §3.1 K1-5/K1-7 与 §3.1.1。
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stockgroup import config
from stockgroup.cli.k1_db import db_size_mb, open_readonly

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from pathlib import Path

# 临时库所在目录名（相对仓库根）；`config.TMP_DIR` 是 data/tmp，这里用仓库根 tmp/
_TEMP_ROOT_NAME = "tmp"

# 临时库目录前缀：带 pid 防并发撞车，带 uuid 防同进程内两次调用互删
_TEMP_PREFIX = "k1_"

# 旁文件后缀，清理时一并删；缺一个都会在 tmp/ 里留垃圾
_SIDE_SUFFIXES: tuple[str, ...] = ("", "-wal", "-shm")


@dataclass
class IngestProbe:
    """一次「建临时库 → 连灌两遍」的实测结果。

    功能：
        承载耗时与两次灌库后的行数，供 K1-5（幂等）与 K1-7（性能）各自取用。

    参数：
        elapsed_sec: 第一次灌库的耗时秒数（`perf_counter` 现测）。
        first_rows: 第一次灌库后的 `COUNT(*)`。
        second_rows: 第二次灌库后的 `COUNT(*)`。
        first_dup: 第一次灌库后的重复组数。
        second_dup: 第二次灌库后的重复组数。
        temp_db_mb: 临时库（主库 + `-wal`）的兆字节数。
        temp_db: 临时库路径文本，供明细引用。

    返回：无。
    异常：无。
    副作用：无。
    """

    elapsed_sec: float
    first_rows: int
    second_rows: int
    first_dup: int
    second_dup: int
    temp_db_mb: float
    temp_db: str = ""


def _temp_dir() -> Path:
    """给出本次探测的专属临时目录。

    功能：
        每次调用一个新 `uuid` 子目录，避免同进程连跑两次时前一次的清理把后一次
        的库删掉（`bench` 用 `pid` 命名，同一进程内跑第二次就会撞上）。

    参数：无。
    返回：尚不存在的目录路径。
    异常：无。
    副作用：无（纯拼接）。
    """
    suffix = f"{_TEMP_PREFIX}{os.getpid()}_{uuid.uuid4().hex[:12]}"
    return config.PROJECT_ROOT / _TEMP_ROOT_NAME / suffix


def count_rows_and_dups(db_path: Path) -> tuple[int, int]:
    """对指定库统计「总行数」与「重复组数」。

    功能：
        幂等判据要的两组数一次取全。只读打开：这两份数只用于判定，没有必要让
        探测再拿写锁。

    参数：
        db_path: 库路径。

    返回：
        `(总行数, 重复组数)`。

    异常：
        `sqlite3.Error`: 查询失败时抛出。

    副作用：只读该库。
    """
    conn = open_readonly(db_path)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM bar").fetchone()[0])
        dup = int(
            conn.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT code, kind, trade_date FROM bar "
                "GROUP BY code, kind, trade_date HAVING COUNT(*) > 1)"
            ).fetchone()[0]
        )
    finally:
        conn.close()
    return total, dup


def source_is_default(src_root: Path) -> bool:
    """判断本次 `--src` 是否就是 `store.ingest_all()` 会读到的那份源。

    功能：
        `store.ingest_all()` 只认 `config.TRADE_DATA_DIR`，不能按 `--src` 换源。
        两者不等时 K1-5/K1-7 的实测就不再是针对本次源目录的，必须如实报「无法
        实测」而不是给出一个错位结论。用 `resolve()` 比对，规避 `data\\..\\data`
        这类写法差异造成的假不等。

        缺省源按 `ingest` 开关裁决：`program` 时为 `COLLECT_OUT_DIR`（本仓
        `data/collect`），`legacy` 时为 `TRADE_DATA_DIR`。

    参数：
        src_root: 本次 `--src` 指向的目录。

    返回：
        True 表示两者指向同一目录。

    异常：无（`resolve()` 对不存在的路径也不抛）。
    副作用：无。
    """
    try:
        return src_root.resolve() == config.trade_data_root().resolve()
    except OSError:
        return False


def probe_ingest() -> IngestProbe:
    """在临时库上连跑两次全量灌库，量出耗时、行数与体积。

    功能：
        建目录 → 建库建表 → 第一次 `ingest_all` 计时 → 数一次 → 第二次
        `ingest_all` → 再数一次 → 量体积 → 删目录。计时只包住第一次的
        `ingest_all`（建表耗时不混进「灌库耗时」，与 `bench` B-2 同口径）。

    参数：无。

    返回：
        实测结果。

    异常：
        `sqlite3.Error`: 建表或灌库失败时抛出。
        `DataMissingError`: 临时目录建不出来时抛出（由 CLI 入口翻退出码 3）。

    副作用：建并删临时目录与其中三个文件；进程内临时切换并还原 `config.TRADE_DATA_DIR`。
    """
    from stockgroup.data import db, store
    from stockgroup.errors import DataMissingError

    target = _temp_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise DataMissingError(f"临时目录建不出来：{target}（{err}）") from err
    db_path = target / "probe.db"
    # store.ingest_all 经 csvio.dataset_dir 固定读 config.TRADE_DATA_DIR，不改它
    # 就会在 ingest=program 下错读旧源；这里只在探测期间临时切到缺省源并还原
    original = config.TRADE_DATA_DIR
    config.TRADE_DATA_DIR = config.trade_data_root()
    try:
        conn = db.connect(db_path)
        try:
            db.apply_migrations(conn)
            started = time.perf_counter()
            store.ingest_all(conn)
            elapsed = time.perf_counter() - started
        finally:
            conn.close()
        first_rows, first_dup = count_rows_and_dups(db_path)
        conn = db.connect(db_path)
        try:
            store.ingest_all(conn)
        finally:
            conn.close()
        second_rows, second_dup = count_rows_and_dups(db_path)
        temp_mb = db_size_mb(db_path)
    finally:
        config.TRADE_DATA_DIR = original
        cleanup_temp(target)
    return IngestProbe(
        elapsed_sec=elapsed,
        first_rows=first_rows,
        second_rows=second_rows,
        first_dup=first_dup,
        second_dup=second_dup,
        temp_db_mb=temp_mb,
        temp_db=str(db_path),
    )


def cleanup_temp(target: Path) -> None:
    """删掉临时库与它的两个旁文件，再删目录。

    功能：
        逐文件删而不是 `shutil.rmtree`：只删本次 `uuid` 目录内的三个已知文件，
        路径由 `_temp_dir()` 生成、与生产库无交集。目录残留一个空壳不致命，
        但文件残留会白占 400 MB。

    参数：
        target: 本次探测的临时目录。

    返回：无。
    异常：无（清理失败不改变判据结论，静默跳过）。
    副作用：删文件与目录。
    """
    for suffix in _SIDE_SUFFIXES:
        side = target / f"probe.db{suffix}"
        try:
            if side.is_file():
                side.unlink()
        except OSError:
            continue
    try:
        target.rmdir()
    except OSError:
        return
