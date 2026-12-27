"""增量 PE 历史库（`data/pe/pe_history.db`）：每日批量入库 + 逐只索引查询。

功能：
    `pct_local` 提速路径的本地缓存。东财同一报表 `RPT_VALUEANALYSIS_DET` 支持按
    交易日取全市场（`filter=(TRADE_DATE='<day>')`、`pageSize=5000`；2026-12-23
    实测 `count=5584 / pages=2`），故每日只需 2 个请求即可把当日全市场 PE_TTM
    入库；分位计算改为「逐只从库取序列」（主键 `(code, trade_date)` 前缀扫描），
    不再对 4606 只逐只请求（逐只实测 ≥490 s / 基准 929.864 s）。

数据口径：
    - 表 `pe_series(code, trade_date, pe_ttm)`，主键 `(code, trade_date)`、
      `WITHOUT ROWID`；`pe_ttm` 落 4 位小数 Decimal 文本，与逐只接口同源同形；
    - 时间按 `YYYY-MM-DD` 文本存（与逐只序列一致），不做 UTC 换算；
    - 只写 `data/pe/`，不写 `data/hub`；库文件与进度文件都不进 git（`/data/` 已忽略）。

依据：`docs/架构/增量PE库设计_20261226.md`（§3.1 存储、§3.2 每日流程、§3.3 回填）。
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.parse
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date as date_cls
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stockgroup import config
from stockgroup.data.hubbuild.sources import net_a
from stockgroup.data.hubbuild.sources.numtext import decimal_text, to_decimal

if TYPE_CHECKING:
    from datetime import date

# 库目录与文件（仅本机缓存，不进仓库）
PE_DIR: Path = config.DATA_DIR / "pe"
PE_DB_PATH: Path = PE_DIR / "pe_history.db"
PROGRESS_PATH: Path = PE_DIR / "backfill_progress.json"

# 批量接口：每页 5000 行（实测 5584 行 / 2 页）
BATCH_PAGE_SIZE: int = 5000
BATCH_URL: str = "https://datacenter-web.eastmoney.com/api/data/v1/get"
BATCH_HEADERS: dict[str, str] = {"Referer": "https://data.eastmoney.com/"}

# 每个批量请求：单次超时 20 s、最多 3 次尝试（即失败重试 2 次）
BATCH_TIMEOUT_S: int = 20
BATCH_ATTEMPTS: int = 3
BATCH_RETRY_DELAY_S: float = 0.6

# 回填并发（每个请求 = 一页全市场）
BACKFILL_WORKERS: int = 8

# 交易日历基准票：逐只序列一次取全，用它反推 A 股交易日集合
CALENDAR_CODE: str = "600519"

# pe_ttm 落盘小数位（与 pct_local 一致）
PE_DECIMALS: int = 4

_SCHEMA_SQL: str = """
CREATE TABLE IF NOT EXISTS pe_series (
    code       TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    pe_ttm     TEXT NOT NULL,
    PRIMARY KEY (code, trade_date)
) WITHOUT ROWID
"""

# 请求计数（本轮进程内累计；回填与每日构建各自重置）
_requests: int = 0


def reset_request_count() -> None:
    """把请求计数清零。

    功能：每次回填或每日构建开始时调用，让上报的「请求数」只覆盖本轮。

    参数：无。

    返回：无。

    异常：无。

    副作用：改写模块级计数。
    """
    global _requests
    _requests = 0


def request_count() -> int:
    """读本轮已发出的 HTTP 请求数。

    参数：无。

    返回：
        请求数（含重试；每次真实尝试计 1）。

    异常：无。

    副作用：无。
    """
    return _requests


def _count_request() -> None:
    """请求计数 +1（内部用）。

    参数：无。

    返回：无。

    异常：无。

    副作用：改写模块级计数。
    """
    global _requests
    _requests += 1


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """打开（必要时创建）PE 库连接，并确保表结构存在。

    功能：目录不存在先建；连接置自动提交（写语句自行 `BEGIN IMMEDIATE`）、
        `PRAGMA foreign_keys = ON`、WAL 日志；建 `pe_series` 表（幂等）。

    参数：
        db_path: 库路径，缺省 `PE_DB_PATH`。

    返回：
        `sqlite3.Connection`。

    异常：
        `sqlite3.Error`: 打不开或建表失败。

    副作用：可能创建目录与库文件；修改连接 PRAGMA。
    """
    path = Path(db_path) if db_path is not None else PE_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=60.0)
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute(_SCHEMA_SQL)
    return conn


def _day_url(day_text: str, page: int) -> str:
    """拼「某交易日全市场」批量请求地址。

    参数：
        day_text: `YYYY-MM-DD`。
        page: 页码（1 起）。

    返回：
        完整 URL（`filter` 内引号不转义）。

    异常：无。

    副作用：无。
    """
    params = {
        "reportName": "RPT_VALUEANALYSIS_DET",
        "columns": "ALL",
        "quoteColumns": "",
        "filter": f"(TRADE_DATE='{day_text}')",
        "pageNumber": str(page),
        "pageSize": str(BATCH_PAGE_SIZE),
        "sortTypes": "1",
        "sortColumns": "SECURITY_CODE",
        "source": "WEB",
        "client": "WEB",
    }
    return BATCH_URL + "?" + urllib.parse.urlencode(params, safe="()'")


def _get_page(day_text: str, page: int) -> dict[str, Any]:
    """取一批全市场行（带 3 次尝试与请求计数）。

    参数：
        day_text: `YYYY-MM-DD`。
        page: 页码（1 起）。

    返回：
        解析后的 JSON 对象（`success=true`）。

    异常：
        `OSError`: 3 次尝试全失败，或接口返回 `success=false`。

    副作用：发起 1～3 次 HTTPS 请求；重试之间 sleep。
    """
    url = _day_url(day_text, page)
    last: Exception | None = None
    for attempt in range(BATCH_ATTEMPTS):
        _count_request()
        try:
            text = net_a.get_text(
                url, BATCH_HEADERS, "utf-8", timeout=BATCH_TIMEOUT_S, retries=1
            )
            payload = json.loads(text)
        except (OSError, ValueError) as err:
            last = err
            if attempt + 1 < BATCH_ATTEMPTS:
                time.sleep(BATCH_RETRY_DELAY_S * (attempt + 1))
            continue
        if not isinstance(payload, dict) or not payload.get("success"):
            last = OSError(f"{day_text} 第 {page} 页 success=false")
            if attempt + 1 < BATCH_ATTEMPTS:
                time.sleep(BATCH_RETRY_DELAY_S * (attempt + 1))
            continue
        return payload
    raise OSError(f"{day_text} 第 {page} 页连续 {BATCH_ATTEMPTS} 次取数失败: {last}")


def _parse_rows(items: Sequence[Any], day_text: str) -> list[tuple[str, str]]:
    """把接口行解析成 `(code, pe文本)`，只留当日、PE 可解析的行。

    参数：
        items: `result.data` 列表。
        day_text: 目标交易日 `YYYY-MM-DD`（丢弃异日行）。

    返回：
        `[(6位代码, 4位小数PE文本)]`；PE 为空/非数/异日的行跳过。

    异常：无。

    副作用：无。
    """
    rows: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("SECURITY_CODE") or "").strip()
        if len(code) != 6 or not code.isdigit():
            continue
        if str(item.get("TRADE_DATE") or "")[:10] != day_text:
            continue
        value = to_decimal(item.get("PE_TTM"))
        if value is None:
            continue
        rows.append((code, decimal_text(value, PE_DECIMALS)))
    return rows


def fetch_day(day: date) -> list[tuple[str, str]]:
    """取某交易日全市场 PE_TTM（翻完 `pages` 页，一般 2 个请求）。

    参数：
        day: 目标交易日。

    返回：
        `[(6位代码, 4位小数PE文本)]`；无数据时为空列表。

    异常：
        `OSError`: 任一页 3 次尝试全失败。

    副作用：发起 `pages` 次量级的 HTTPS 请求。
    """
    day_text = day.isoformat()
    first = _get_page(day_text, 1)
    result = first.get("result") or {}
    pages = int(result.get("pages") or 1)
    rows = _parse_rows(result.get("data") or [], day_text)
    for page in range(2, pages + 1):
        more = _get_page(day_text, page)
        rows.extend(
            _parse_rows(((more.get("result") or {}).get("data")) or [], day_text)
        )
    return rows


def upsert_day(
    conn: sqlite3.Connection, day_text: str, rows: Sequence[tuple[str, str]]
) -> int:
    """把某交易日全市场行整批写库（`INSERT OR REPLACE`，`BEGIN IMMEDIATE`）。

    功能：一日一个事务；同 `(code, trade_date)` 重复写只覆盖不报错，故回填可
        重跑、当日批量可重复入库。

    参数：
        conn: 已打开的库连接（`isolation_level=None`）。
        day_text: `YYYY-MM-DD`。
        rows: `[(code, pe文本)]`。

    返回：
        写入行数。

    异常：
        `sqlite3.Error`: 写库失败（事务回滚）。

    副作用：修改库内容。
    """
    if not rows:
        return 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO pe_series (code, trade_date, pe_ttm) VALUES (?, ?, ?)",
            ((code, day_text, text) for code, text in rows),
        )
    except sqlite3.Error:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return len(rows)


def series_window(
    conn: sqlite3.Connection,
    code: str,
    until: str | None = None,
) -> list[tuple[str, str]]:
    """取单只入库的 PE 点（可按截止日截断），按日期升序。

    功能：主键 `(code, trade_date)` 前缀扫描；窗口裁剪交由
        `pct_local_a.rank_percent` 按「最后交易日回推 5 个自然年」做，保证与逐只
        路径同一算法、同一窗口。`until` 非空时只取 `trade_date <= until` 的点
        ——历史日回放必须带它，否则 `rank_percent` 会把序列末尾当成「当日」，
        历史日拿到最新值（2026-12-26 实测 12-23 与 12-25 的 pct_local 4606 行
        全同，即此缺陷）。

    参数：
        conn: 库连接。
        code: 6 位代码。
        until: 截止交易日 `YYYY-MM-DD`（含当日）；为空表示不截断。

    返回：
        `[(YYYY-MM-DD, PE文本)]`，升序；无行时为空列表。

    异常：
        `sqlite3.Error`: 查询失败。

    副作用：只读。
    """
    if until is None:
        cursor = conn.execute(
            "SELECT trade_date, pe_ttm FROM pe_series WHERE code = ?"
            " ORDER BY trade_date",
            (code,),
        )
    else:
        cursor = conn.execute(
            "SELECT trade_date, pe_ttm FROM pe_series WHERE code = ?"
            " AND trade_date <= ? ORDER BY trade_date",
            (code, until),
        )
    return [(str(day), str(text)) for day, text in cursor.fetchall()]


def has_day_row(conn: sqlite3.Connection, code: str, day_text: str) -> bool:
    """判断库里某只某日是否有 PE 行。

    参数：
        conn: 库连接。
        code: 6 位代码。
        day_text: `YYYY-MM-DD`。

    返回：
        有行 True。

    异常：
        `sqlite3.Error`: 查询失败。

    副作用：只读。
    """
    row = conn.execute(
        "SELECT 1 FROM pe_series WHERE code = ? AND trade_date = ?", (code, day_text)
    ).fetchone()
    return row is not None


def calendar_days(conn: sqlite3.Connection | None = None) -> list[str]:
    """用 `600519` 的逐只序列反推回填所需的交易日集合（最近 5 个自然年）。

    功能：逐只接口一次取全（约 1250 行），按最后交易日回推 5 个自然年取日期，
        升序返回。库里已有 `600519` 的点也照样以接口为准，避免把「库内缺口」
        当成「非交易日」。

    参数：
        conn: 未使用，保留以兼容调用方签名（可传 None）。

    返回：
        `['YYYY-MM-DD', …]`，升序。

    异常：
        `OSError` / `ValueError`: 序列取不到或为空。

    副作用：发起 1 次 HTTPS 请求。
    """
    # 延迟导入：pct_local 生产路径反向依赖本模块，模块级互相 import 会成环
    from stockgroup.data.hubbuild.sources.pct_local_a import fetch_series, window_start

    series = fetch_series(CALENDAR_CODE)
    if not series:
        raise ValueError(f"{CALENDAR_CODE} 无 PE 序列，无法反推交易日历")
    last_day = date_cls.fromisoformat(series[-1][0])
    start_text = window_start(last_day).isoformat()
    return [day for day, _text in series if day >= start_text]


def _read_progress(progress_path: Path) -> dict[str, Any]:
    """读回填进度文件；不存在或损坏时返回空进度。

    参数：
        progress_path: 进度文件路径。

    返回：
        `{"days_done": [...], "days_failed": {...}, "rows": int, "requests": int}`。

    异常：无（损坏按空进度处理，回填会用 `INSERT OR REPLACE` 幂等重跑）。

    副作用：只读文件。
    """
    empty: dict[str, Any] = {
        "days_done": [],
        "days_failed": {},
        "rows": 0,
        "requests": 0,
    }
    if not progress_path.is_file():
        return empty
    try:
        loaded = json.loads(progress_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(loaded, dict):
        return empty
    done = loaded.get("days_done")
    failed = loaded.get("days_failed")
    return {
        "days_done": [str(item) for item in done] if isinstance(done, list) else [],
        "days_failed": failed if isinstance(failed, dict) else {},
        "rows": int(loaded.get("rows") or 0),
        "requests": int(loaded.get("requests") or 0),
    }


def _write_progress(progress_path: Path, state: dict[str, Any]) -> None:
    """把回填进度落盘（原子替换）。

    参数：
        progress_path: 进度文件路径。
        state: `days_done`/`days_failed`/`rows`/`requests` 等。

    返回：无。

    异常：
        `OSError`: 写文件失败。

    副作用：写文件（临时文件 + `replace`）。
    """
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(state)
    payload["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    temp = progress_path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(progress_path)


def db_stats(
    conn: sqlite3.Connection, min_points: int | None = None
) -> dict[str, object]:
    """统计库体量：总行数、代码数、窗口点数低于采信下限的票数。

    参数：
        conn: 库连接。
        min_points: 采信下限，缺省取 `pct_local_a.MIN_POINTS`。

    返回：
        `{"rows", "codes", "first_day", "last_day", "below_min_codes", "min_points"}`。

    异常：
        `sqlite3.Error`: 查询失败。

    副作用：只读。
    """
    from stockgroup.data.hubbuild.sources.pct_local_a import MIN_POINTS, window_start

    limit = MIN_POINTS if min_points is None else min_points
    total = int(conn.execute("SELECT COUNT(*) FROM pe_series").fetchone()[0])
    codes = [
        str(row[0])
        for row in conn.execute("SELECT DISTINCT code FROM pe_series ORDER BY code")
    ]
    first_day, last_day = conn.execute(
        "SELECT MIN(trade_date), MAX(trade_date) FROM pe_series"
    ).fetchone()
    below = 0
    if last_day:
        start_text = window_start(date_cls.fromisoformat(str(last_day))).isoformat()
        for code in codes:
            points = int(
                conn.execute(
                    "SELECT COUNT(*) FROM pe_series WHERE code = ? AND trade_date >= ?",
                    (code, start_text),
                ).fetchone()[0]
            )
            if points < limit:
                below += 1
    return {
        "rows": total,
        "codes": len(codes),
        "first_day": str(first_day or ""),
        "last_day": str(last_day or ""),
        "below_min_codes": below,
        "min_points": limit,
    }


def backfill(
    db_path: Path | str | None = None,
    progress_path: Path | str | None = None,
    workers: int = BACKFILL_WORKERS,
    days: Iterable[str] | None = None,
    log: Any = None,
) -> dict[str, object]:
    """一次性回填 5 年 PE 历史（并发取数 + 串行写库 + 断点续跑）。

    功能：交易日历取 `600519` 序列的最近 5 个自然年；每个交易日一次批量请求
        （约 2 页）取全市场，主线程按日 `INSERT OR REPLACE` 入库；每完成一日
        更新进度文件，重跑时跳过 `days_done`。只写 `data/pe/`，不碰 `data/hub`。

    参数：
        db_path: 库路径，缺省 `PE_DB_PATH`。
        progress_path: 进度文件，缺省 `PROGRESS_PATH`。
        workers: 并发取数线程数（缺省 8）。
        days: 指定交易日集合（测试用）；缺省按交易日历。
        log: 每完成一日的回调（如 `print`），缺省静默。

    返回：
        `{"days", "done", "failed", "rows", "requests", "elapsed_s",
        "db_bytes", "stats"}`。

    异常：
        `OSError` / `ValueError`: 交易日历取不到时抛出；单日失败只记录不中断。

    副作用：写库与进度文件；发起 2× 交易日数 次量级的 HTTPS 请求。
    """
    path = Path(db_path) if db_path is not None else PE_DB_PATH
    progress = Path(progress_path) if progress_path is not None else PROGRESS_PATH
    conn = connect(path)
    reset_request_count()
    started = time.perf_counter()
    try:
        state = _read_progress(progress)
        done_set = set(state["days_done"])
        target = list(days) if days is not None else calendar_days(conn)
        pending = [day for day in target if day not in done_set]
        failed: dict[str, str] = dict(state["days_failed"])
        rows_written = int(state["rows"])
        finished = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(fetch_day, date_cls.fromisoformat(day)): day
                for day in pending
            }
            for future in as_completed(futures):
                day_text = futures[future]
                try:
                    day_rows = future.result()
                    written = upsert_day(conn, day_text, day_rows)
                except (OSError, ValueError, sqlite3.Error) as err:
                    failed[day_text] = f"{type(err).__name__}: {err}"[:200]
                    if log is not None:
                        log(f"[fail] {day_text}: {failed[day_text]}")
                    continue
                rows_written += written
                failed.pop(day_text, None)
                done_set.add(day_text)
                finished += 1
                state["days_done"] = sorted(done_set)
                state["days_failed"] = failed
                state["rows"] = rows_written
                state["requests"] = request_count()
                _write_progress(progress, state)
                if log is not None:
                    log(f"[ok] {day_text} rows={written} total={rows_written}")
        elapsed = time.perf_counter() - started
        summary = db_stats(conn)
        # WAL 里还有未落盘页，checkpoint 后才能用文件大小如实报库体量
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {
            "days": len(target),
            "done": finished,
            "failed": len(failed),
            "rows": rows_written,
            "requests": request_count(),
            "elapsed_s": round(elapsed, 3),
            "db_bytes": path.stat().st_size if path.is_file() else 0,
            "stats": summary,
        }
    finally:
        conn.close()


def _build_parser() -> Any:
    """构造命令行参数解析器（回填/统计两种动作）。

    参数：无。

    返回：
        `argparse.ArgumentParser`。

    异常：无。

    副作用：无。
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m stockgroup.data.hubbuild.pe_history",
        description="增量 PE 历史库：一次性回填 / 库体量统计",
    )
    parser.add_argument(
        "--backfill", action="store_true", help="执行（或续跑）5 年回填"
    )
    parser.add_argument("--stats", action="store_true", help="只打印库体量统计")
    parser.add_argument(
        "--db", default=None, help="库路径（缺省 data/pe/pe_history.db）"
    )
    parser.add_argument(
        "--workers", type=int, default=BACKFILL_WORKERS, help="回填并发"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：`--backfill` 回填、`--stats` 统计。

    参数：
        argv: 参数列表，缺省取 `sys.argv[1:]`。

    返回：
        进程退出码（0 成功）。

    异常：
        `SystemExit`: 参数错误。

    副作用：回填时写库与进度文件。
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    db_path = Path(args.db) if args.db else PE_DB_PATH
    if args.backfill:
        result = backfill(db_path=db_path, workers=int(args.workers), log=print)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    if args.stats:
        conn = connect(db_path)
        try:
            print(json.dumps(db_stats(conn), ensure_ascii=False, indent=1))
        finally:
            conn.close()
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
