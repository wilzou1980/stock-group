"""`bar` 表写入层：行情 K 线的 UPSERT 与统计。

功能：
    只负责一件事：把 `trade_data/<kind>/<code>.csv` 的行写进 `bar` 表。不读
    `data_hub`、不建任何派生表、不做业务判定。价格一律经
    `stockgroup/data/money.py` 的 `yuan_to_cents()` 转整数分；成交量按「手」
    原样保留，不做股与手的换算（换算是口径问题，不是本层职责）。

为什么用 `ON CONFLICT ... DO UPDATE` 而不是 `INSERT OR REPLACE`：
    `REPLACE` 的语义是先 DELETE 再 INSERT，`id` 会换新值。现在没有外键指向
    `bar`，但一旦有表按 `bar.id` 引用（回放、对比），历史行会静默指向错误
    对象。所以固定用 UPSERT，并让 `created_at` 保持首值、只刷新 `updated_at`。

为什么必须单事务：
    2,906,532 行的量级下，逐行提交会把库写到数百秒并让 `-wal` 疯狂膨胀；
    单事务批量 `executemany` 是 180 s 验收线的前提（实测 82.67 s）。

参数：
    见各函数签名。

返回：
    见各函数签名。

异常：
    `ContractError`: 行结构不符、价格或成交量无法换算时抛出，计入坏行统计。

副作用：
    向 `bar` 表写入/更新行，并产生 `-wal`/`-shm` 旁文件。

依据：
    `specs/001-stockgroup-pipeline/data-model.md` §2.1（`bar` 表结构与唯一索引）、
    §2.8（迁移与写入顺序）；`contracts/cli-contracts.md` 第 3 节（`ingest` 验收）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from stockgroup import config
from stockgroup.data import csvio, db
from stockgroup.data.money import yuan_to_cents
from stockgroup.errors import ContractError

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from collections.abc import Iterator

# `bar` 表的列清单，顺序与 001_建行情表.sql 一致；UPSERT 语句按它拼
BAR_COLUMNS: tuple[str, ...] = (
    "code",
    "kind",
    "trade_date",
    "open_cents",
    "high_cents",
    "low_cents",
    "close_cents",
    "vol",
    "created_at",
    "updated_at",
)

# UPSERT 语句：唯一键是 (kind, code, trade_date)，冲突时更新行情列与 updated_at
# created_at 故意不在 SET 里——保留首次写入时刻，才能分辨「这行是什么时候进来的」
_UPSERT_SQL: str = """
INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, low_cents,
                 close_cents, vol, created_at, updated_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (kind, code, trade_date) DO UPDATE SET
    open_cents = excluded.open_cents,
    high_cents = excluded.high_cents,
    low_cents  = excluded.low_cents,
    close_cents = excluded.close_cents,
    vol        = excluded.vol,
    updated_at = excluded.updated_at
"""

# 千分位与空白都可能出现在上游手改过的文件里，换算前先剥掉；不做更宽松的清洗
_NOISE_CHARS: str = " ,\t"

# 每次 executemany 的行数；2,906,532 行分批写，峰值内存与提交次数都受控
CHUNK_ROWS: int = 50_000


@dataclass(slots=True)
class IngestStat:
    """一次灌库的统计结果。

    功能：
        承载「文件数、写入行数、坏行数」三类计数，供 `cmd_ingest` 拼输出与
        判退出码。字段全为整数，不含时间戳（时间由调用方算）。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 扫描到的 K 线文件总数（daily + etf + index）
    files: int = 0
    # 其中 daily 类别的文件数
    daily_files: int = 0
    # 其中 etf 类别的文件数
    etf_files: int = 0
    # 其中 index 类别的文件数
    index_files: int = 0
    # 成功写入（含更新）的行数
    rows: int = 0
    # 解析失败被跳过的行数；非 0 时 cmd_ingest 退 2
    bad: int = 0


def utc_now_text() -> str:
    """给出当前的 UTC 时间文本。

    功能：
        全仓库统一的时间戳格式：`'YYYY-MM-DD HH:MM:SS'`（规范 1.6，UTC）。
        不用 `datetime.now()`——那个返回本地时间，会让同一批数据在不同时区
        机器上产生不同 `created_at`。

    参数：无。

    返回：
        UTC 时间文本。

    异常：无。

    副作用：无。
    """
    return datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)


def parse_vol_cents(text: str) -> int:
    """把 CSV 里的成交量字段转成整数手。

    功能：
        成交量单位是「手」，是腾讯返回的原始值。正常是整数串，但也见过
        `'2232641.0'` 这类带小数的写法；用 `Decimal` 判是否真是整数，
        是则取整，否则报契约错——**不静默四舍五入**，因为有小数就意味着上游
        换过单位，悄悄取整会把口径问题埋进库里。

    参数：
        text: CSV 原始字段值。

    返回：
        整数手。

    异常：
        `ContractError`: 空值、无法解析、负数或非整数。

    副作用：无。
    """
    cleaned = text.strip(_NOISE_CHARS)
    if not cleaned:
        raise ContractError(f"成交量字段为空：{text!r}")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as err:
        raise ContractError(f"成交量无法解析为数字：{text!r}") from err
    if not amount.is_finite():
        raise ContractError(f"成交量必须是有限数：{text!r}")
    if amount < 0:
        raise ContractError(f"成交量不能为负：{text!r}")
    if amount != amount.to_integral_value():
        raise ContractError(
            f"成交量应为整数手，收到小数 {text!r}；可能是上游换了单位，需先确认口径"
        )
    return int(amount)


def parse_price_cents(text: str) -> int:
    """把 CSV 里的价格字段转成整数分。

    功能：
        剥掉千分位后交给 `money.yuan_to_cents()`——全仓库唯一的元转分换算。
        这样舍入口径（`ROUND_HALF_UP`）与禁 float 的约束集中在一处。

    参数：
        text: CSV 原始价格字段值（四位小数字符串）。

    返回：
        整数分。

    异常：
        `ContractError`: 空值或无法解析。

    副作用：无。
    """
    cleaned = text.strip(_NOISE_CHARS)
    if not cleaned:
        raise ContractError(f"价格字段为空：{text!r}")
    try:
        return yuan_to_cents(cleaned)
    except (ValueError, ArithmeticError) as err:
        raise ContractError(f"价格无法换算为整数分：{text!r}（{err}）") from err


def build_bar_row(
    kind: str, code: str, fields: list[str], now: str
) -> tuple[object, ...]:
    """把一行 CSV 字段拼成 `bar` 的插入参数。

    功能：
        列序固定为 `BAR_COLUMNS`：`code, kind, trade_date, open, high, low,
        close, vol, created_at, updated_at`。日期只做形状校验（日历合法性由
        参数归一化那一层负责），价格与成交量走各自换算函数。

    参数：
        kind: 类别名，`daily` / `etf` / `index`。
        code: 6 位证券代码。
        fields: CSV 一行的六个字段 `[date, open, high, low, close, vol]`。
        now: UTC 时间文本，`created_at` 与 `updated_at` 同取此值。

    返回：
        可直接交给 `executemany` 的参数元组。

    异常：
        `ContractError`: 字段数不符、日期形状不对、价格或成交量不可换算。

    副作用：无。
    """
    if len(fields) != len(csvio.KLINE_COLUMNS):
        raise ContractError(
            f"{kind}/{code}.csv 数据行字段数不符：期望 {len(csvio.KLINE_COLUMNS)} 个，实际 {len(fields)} 个"
        )
    trade_date = fields[0].strip()
    if not csvio.is_kline_date(trade_date):
        raise ContractError(f"交易日不是 'YYYY-MM-DD'：{trade_date!r}")
    return (
        code,
        kind,
        trade_date,
        parse_price_cents(fields[1]),
        parse_price_cents(fields[2]),
        parse_price_cents(fields[3]),
        parse_price_cents(fields[4]),
        parse_vol_cents(fields[5]),
        now,
        now,
    )


def _write_batch(conn: sqlite3.Connection, rows: list[tuple[object, ...]]) -> int:
    """把一批参数元组写进 `bar` 表。

    功能：
        只做 `executemany`，**自己不开事务**。事务由调用方（`ingest_all()` 或
        `ingest_since()`）开一次、覆盖整批文件——实测每只证券各开一个事务时，
        4,617 次提交的 fsync 会把灌库拖到 80 分钟量级，离 180 s 验收线差两个
        数量级；改成整批一个事务后回到秒级。

    参数：
        conn: 已开启外键、且已处在事务中的连接。
        rows: `build_bar_row()` 产出的参数元组列表。

    返回：
        本次提交的行数。

    异常：
        sqlite3.Error: 写入失败时抛出（事务由调用方回滚）。

    副作用：
        写 `bar` 表。
    """
    if not rows:
        return 0
    conn.executemany(_UPSERT_SQL, rows)
    return len(rows)


def _iter_source_rows(
    kind: str,
    code: str,
    since_date: str | None,
    now: str,
    stat: IngestStat,
) -> Iterator[tuple[object, ...]]:
    """逐行产出来自一个 K 线文件的 `bar` 参数元组。

    功能：
        读 → 逐行换算 → 产出。坏行（价格空、成交量为小数、字段数不符）跳过并
        累加 `stat.bad`，其余行照常产出——上游偶发坏行不该让整批 4,617 个文件
        全废，但坏行数必须如实上报，由 `cmd_ingest` 判退出码 2。

    参数：
        kind: 类别名，`daily` / `etf` / `index`。
        code: 证券代码。
        since_date: 起始交易日（含）；None 表示不过滤。
        now: UTC 时间文本，供 `created_at`/`updated_at` 用。
        stat: 就地累加的统计对象。

    返回：
        迭代器，每项是一条可直接 `executemany` 的参数元组。

    异常：
        ContractError: 文件缺失或表头不符时抛出（不是行级问题，应当停下）。

    副作用：
        读取该文件，并修改入参 `stat.bad`。
    """
    for fields in csvio.iter_rows(csvio.kline_path(kind, code), csvio.KLINE_COLUMNS):
        if since_date is not None and fields[0].strip() < since_date:
            continue
        try:
            yield build_bar_row(kind, code, fields, now)
        except ContractError:
            stat.bad += 1


def _ingest_kinds(
    conn: sqlite3.Connection,
    since_date: str | None,
    rebuild_from: str | None = None,
) -> IngestStat:
    """按 daily → etf → index 顺序把三种类别灌进 `bar`，整批只开一个事务。

    功能：
        三种模式共用：`since_date` 为 None 即全量，否则只写该日及之后的行。
        文件数现场从目录数出来，不写死 4617——写死会让验收数字永远「通过」而
        实际已经偏离（规范 §3.6）。

        重建模式（`rebuild_from` 非 None）的 DELETE 与后续 INSERT 放在**同一个
        事务**里：`--full` 的语义是「该日及之后重建」，删除和补写必须同生共死。
        分成两个事务会出现「删掉了、补的时候表头坏了、只剩删除」的数据丢失——
        坏表头抛 `ContractError` 时只有后一个事务回滚，先提交的 DELETE 追不回来。

        写入按 `CHUNK_ROWS` 分段 `executemany`，避免一次性构造 290 万行的参数
        列表把内存打满；事务仍只有一个，因此 fsync 只发生一次。

    参数：
        conn: 已开启外键的连接。
        since_date: 起始交易日（含）；None 表示全量。
        rebuild_from: 重建起点（含）；非 None 时先在同一事务内删掉该日及之后的
            行再重灌，None 表示只增量 UPSERT 不删任何行。

    返回：
        汇总统计，含各类别文件数与总行数、坏行数。

    异常：
        sqlite3.Error: 写库失败时抛出（整批回滚）。
        ContractError: 某个文件表头不符或不存在时抛出（整批回滚，含 DELETE）。

    副作用：
        写 `bar` 表（重建模式下先删后写，同一事务）。
    """
    stat = IngestStat()
    now = utc_now_text()
    with db.transaction(conn) as tx:
        # 重建的删除必须与下面的灌入同事务：中途抛 ContractError 时整体回滚，
        # 库里仍是删除前的完整数据，不会出现「删了没补上」的缺口
        if rebuild_from is not None:
            tx.execute("DELETE FROM bar WHERE trade_date >= ?", (rebuild_from,))
        for kind in csvio.KLINE_KINDS:
            codes = csvio.list_kline_codes(kind)
            if kind == "daily":
                stat.daily_files = len(codes)
            elif kind == "etf":
                stat.etf_files = len(codes)
            else:
                stat.index_files = len(codes)
            stat.files += len(codes)
            chunk: list[tuple[object, ...]] = []
            for code in codes:
                for row in _iter_source_rows(kind, code, since_date, now, stat):
                    chunk.append(row)
                    if len(chunk) >= CHUNK_ROWS:
                        stat.rows += _write_batch(tx, chunk)
                        chunk = []
            stat.rows += _write_batch(tx, chunk)
    return stat


def ingest_all(conn: sqlite3.Connection) -> IngestStat:
    """全量灌入 `daily` + `etf` + `index` 三个目录。

    功能：
        等价于 `_ingest_kinds(conn, None)`，保留具名入口便于调用方表达意图。

    参数：
        conn: 已开启外键的连接。

    返回：
        汇总统计。

    异常：
        sqlite3.Error: 写库失败时抛出。
        ContractError: 某个文件表头不符或不存在时抛出。

    副作用：
        写 `bar` 表。
    """
    return _ingest_kinds(conn, None)


def ingest_since(
    conn: sqlite3.Connection,
    since_date: str,
    rebuild_from: str | None = None,
) -> IngestStat:
    """增量灌入：只写 `trade_date >= since_date` 的行。

    功能：
        默认增量模式。仍然逐文件扫描（源文件是整份历史，没有按日切片），
        但只把目标日及之后的行放进批次——这样日常一天灌库不会重写 60 万行历史。

        `rebuild_from` 非 None 即 `--full` 重建：先在同一事务里删掉该日及之后的
        行再重灌。删除与灌入同事务是硬要求，否则中途坏表头会留下「删了没补上」
        的数据缺口（W33 P0）。

    参数：
        conn: 已开启外键的连接。
        since_date: 起始交易日，`'YYYY-MM-DD'`，含当日。
        rebuild_from: 重建起点，`'YYYY-MM-DD'`，含当日；None 表示纯增量不删行。

    返回：
        汇总统计。

    异常：
        sqlite3.Error: 写库失败时抛出。
        ContractError: 文件表头不符或日期形状不对时抛出（含 DELETE 一并回滚）。

    副作用：
        写 `bar` 表；重建模式下先删该日及之后的行。
    """
    return _ingest_kinds(conn, since_date, rebuild_from=rebuild_from)


def count_rows(conn: sqlite3.Connection, kind: str | None = None) -> int:
    """数出 `bar` 表行数（可按类别过滤）。

    功能：
        给 `cmd_ingest` 输出与自检用；也用于「灌前灌后」对比。

    参数：
        conn: 目标库连接。
        kind: 类别名；None 表示不分类别。

    返回：
        行数。

    异常：
        sqlite3.Error: 查询失败时抛出。

    副作用：无，只读。
    """
    if kind is None:
        row = conn.execute("SELECT count(*) AS n FROM bar").fetchone()
    else:
        row = conn.execute(
            "SELECT count(*) AS n FROM bar WHERE kind = ?", (kind,)
        ).fetchone()
    return int(row[0] if not isinstance(row, sqlite3.Row) else row["n"])
