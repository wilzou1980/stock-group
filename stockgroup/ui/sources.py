"""只读数据来源：把「有没有真数据」如实问一遍，拿不到就返回 None/空。

功能：为 UI 视图层提供唯一的数据入口。全部函数只读，绝不建表、不写入、
      不在缺数据时编造占位值——拿不到就是 None 或空列表，由模板渲染空态。
参数：见各函数。
返回：见各函数；缺数据一律 None / 空列表 / 空字典。
异常：全部内部消化并在返回值里体现（`ok=False`），不向上抛，
      因为「数据缺失」对看板是正常状态，不是异常。
副作用：只读打开 SQLite（`mode=ro`，不触发写锁）与读取磁盘上的 JSON/CSV 元数据。

依据：`.specify/memory/constitution.md` 第五条（UI 只读 + 唯一写入口）；
      `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §9.1（进度文件）。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from stockgroup import config

# ---------- 常量：全部取自 config，不在本模块重复写死 ----------

# 进度文件轮询超时：契约规定 updated_at 距今超过该秒数且仍在 RUNNING 即「疑似中断」
PROGRESS_STALL_SECONDS: int = 1800

# gaps 文件名的严格形状：gaps_<8位日期>，不含 gaps_financial_<日期> 等派生缺口
_GAPS_STEM_RE = re.compile(r"gaps_(\d{8})")

# 七阶段名：逐字取 cli-contracts.md §9.1，不许改写
STAGE_NAMES: tuple[str, ...] = (
    "采集行情",
    "数据门禁",
    "选股",
    "交易员决策",
    "全轮校验",
    "报告",
    "邮件",
)


def today_dashed() -> str:
    """取服务器当日（东八区本机时间），供页面标注与进度文件定位。

    功能：统一「服务器当日」的唯一来源，避免各处各取一次时间导致跨零点不一致。
    参数：无。
    返回：形如 "2026-12-11" 的日期串。
    异常：无。
    副作用：无（只读系统时钟）。
    """
    return date.today().strftime(config.DATE_FORMAT_DASHED)


def today_compact() -> str:
    """取服务器当日的紧凑 8 位形式，供进度文件路径使用。

    功能：`data/outputs/<YYYYMMDD>/run_progress.json` 用紧凑日期，本函数保证口径一致。
    参数：无。
    返回：形如 "20261211" 的日期串。
    异常：无。
    副作用：无（只读系统时钟）。
    """
    return date.today().strftime(config.DATE_FORMAT_COMPACT)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """以只读方式打开数据库，绝不触发写事务。

    功能：用 SQLite URI 的 `mode=ro` 打开，保证 UI 不可能写入，
          也不会因 BEGIN IMMEDIATE 与 CLI 抢锁而卡住。
    参数：
        db_path: 数据库文件绝对路径。
    返回：
        只读连接对象，调用方负责 close。
    异常：
        sqlite3.Error: 文件不存在或无法以只读打开时抛出，由调用方转成空态。
    副作用：打开一个只读文件描述符。
    """
    uri = f"file:{db_path.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=3.0)


def read_accounts() -> dict[str, Any]:
    """读三账户本金与现金余额。

    功能：只取 account 表的真实行；表为空或库不存在时返回空列表空态。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "rows": [...], "error": str|None}。
        rows 每项含 id / trader / principal_cents / cash_cents。
    异常：无（内部消化）。
    副作用：只读打开数据库一次。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "rows": [], "error": f"数据库不存在：{config.DB_PATH}"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            cur = conn.execute(
                "SELECT id, trader, principal_cents, cash_cents FROM account ORDER BY id"
            )
            rows = [
                {
                    "id": r[0],
                    "trader": r[1],
                    "principal_cents": r[2],
                    "cash_cents": r[3],
                }
                for r in cur.fetchall()
            ]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "rows": [], "error": f"读取 account 失败：{exc}"}
    return {"ok": True, "rows": rows, "error": None}


def read_caliber() -> dict[str, Any]:
    """读口径沿革（caliber 表）。

    功能：按生效日期倒序取全部口径记录，供「口径沿革与断点」区块渲染。
    参数：无。
    返回：
        {"ok": bool, "rows": [...], "error": str|None}；
        rows 每项含 effective_date / item / value / reason / affected_count。
    异常：无（内部消化）。
    副作用：只读打开数据库一次。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "rows": [], "error": f"数据库不存在：{config.DB_PATH}"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            cur = conn.execute(
                "SELECT effective_date, item, value, reason, affected_count "
                "FROM caliber ORDER BY effective_date DESC, id DESC"
            )
            rows = [
                {
                    "effective_date": r[0],
                    "item": r[1],
                    "value": r[2],
                    "reason": r[3],
                    "affected_count": r[4],
                }
                for r in cur.fetchall()
            ]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "rows": [], "error": f"读取 caliber 失败：{exc}"}
    return {"ok": True, "rows": rows, "error": None}


def read_bar_coverage() -> dict[str, Any]:
    """读 bar 表的分 kind 行数与日期覆盖区间。

    功能：给出库里真实的行情覆盖事实，不猜、不补。
    参数：无。
    返回：
        {"ok": bool, "kinds": {kind: {"rows": int, "min": str|None, "max": str|None}},
         "total_rows": int, "error": str|None}。
    异常：无（内部消化）。
    副作用：只读扫一次聚合（走 kind 索引，2 秒内）。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "kinds": {}, "total_rows": 0, "error": "数据库不存在"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            cur = conn.execute(
                "SELECT kind, COUNT(*), MIN(trade_date), MAX(trade_date) "
                "FROM bar GROUP BY kind ORDER BY kind"
            )
            kinds: dict[str, dict[str, Any]] = {}
            total = 0
            for kind, cnt, dmin, dmax in cur.fetchall():
                kinds[str(kind)] = {"rows": int(cnt), "min": dmin, "max": dmax}
                total += int(cnt)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "kinds": {}, "total_rows": 0, "error": f"读取 bar 失败：{exc}"}
    return {"ok": True, "kinds": kinds, "total_rows": total, "error": None}


def read_bar_latest_date() -> dict[str, Any]:
    """读库中 bar 表（daily）的最新交易日，作为看板默认显示的数据日。

    功能：把「看板默认显示哪一天」这件事从服务器时钟改为库里的事实。
          用户 2026-12-12 拍板：看板默认显示 2026-12-09，即 bar 最新交易日；
          故本函数是页面 as_of 的唯一来源，只有它读不到时才回退到服务器当日。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "date": "YYYY-MM-DD"|None, "source": "bar"|"server", "error": str|None}。
        bar 有数据时 date 为最新交易日、source="bar"；
        库/表缺失或无行时 date 为服务器当日、source="server"（并在页面上写明回退原因）。
    异常：无（内部消化）。
    副作用：只读打开数据库一次，走 trade_date 索引取 MAX，不做全表扫描。
    说明：只认 kind='daily'（个股日 K）。etf/index 的最新日与它同日，但语义上
          「数据日」指行情层交付的那一天，个股日 K 是主口径，故不取三者的交集
          ——交集会在某一类滞后时把整块看板拖回更早的日期，反而失真。
    """
    today = date.today().strftime(config.DATE_FORMAT_DASHED)
    if not config.DB_PATH.is_file():
        return {
            "ok": True,
            "date": today,
            "source": "server",
            "error": f"数据库不存在（{config.DB_PATH}），数据日回退为服务器当日",
        }
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            row = conn.execute(
                "SELECT MAX(trade_date) FROM bar WHERE kind = 'daily'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "ok": True,
            "date": today,
            "source": "server",
            "error": f"读取 bar 最新交易日失败（{exc}），数据日回退为服务器当日",
        }
    latest = row[0] if row else None
    if not latest:
        return {
            "ok": True,
            "date": today,
            "source": "server",
            "error": "bar 表无 daily 行，数据日回退为服务器当日",
        }
    return {"ok": True, "date": str(latest), "source": "bar", "error": None}


def read_table_row_counts() -> dict[str, Any]:
    """读交易类四表与 account 的真实行数，用于如实呈现「有没有数据」。

    功能：trade / holding / ratchet / stopcount 零行是当前真实状态，
          本函数只报行数，不解释、不补值。
    参数：无。
    返回：
        {"ok": bool, "counts": {表名: int}, "error": str|None}。
    异常：无（内部消化）。
    副作用：只读打开数据库一次，四表各一次 COUNT(*)。
    """
    tables = ("account", "trade", "holding", "ratchet", "stopcount", "caliber")
    if not config.DB_PATH.is_file():
        return {"ok": False, "counts": {}, "error": "数据库不存在"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            counts: dict[str, int] = {}
            for name in tables:
                counts[name] = int(
                    conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                )
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "counts": {}, "error": f"读取行数失败：{exc}"}
    return {"ok": True, "counts": counts, "error": None}


def read_trade_data_meta() -> dict[str, Any]:
    """读外部行情层的 meta.json（只读目录 D:/AI文档/BOT）。

    功能：给出采集层的真实交付事实（只数、最新日、fail、快照缺口）。
    参数：无。
    返回：
        {"ok": bool, "meta": dict|None, "error": str|None}。
    异常：无（内部消化）。
    副作用：只读一个 JSON 文件。
    """
    meta_path = config.TRADE_DATA_DIR / "meta.json"
    if not meta_path.is_file():
        return {"ok": False, "meta": None, "error": f"meta.json 不存在：{meta_path}"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "meta": None, "error": f"meta.json 解析失败：{exc}"}
    return {"ok": True, "meta": meta, "error": None}


def _progress_payload(
    *,
    ok: bool,
    state: str,
    progress: dict[str, Any] | None,
    lock_held: bool,
    stalled: bool,
    compact: str,
    error: str | None,
) -> dict[str, Any]:
    """拼进度回包（六个分支字段一律齐全，免得调用方各自造字典）。

    功能：把 `read_run_progress` 各分支的公共字段收成一处，
          杜绝某个分支少字段导致渲染层 KeyError。
    参数：
        ok: 读取本身是否成功。
        state: NOT_STARTED / RUNNING / SUCCESS / FAILED / STALLED / MALFORMED。
        progress: 进度文件原文，无则 None。
        lock_held: CLI 锁是否存在。
        stalled: 是否判定为卡住。
        compact: 跑批日紧凑串。
        error: 失败原因，无则 None。
    返回：
        可直接返回给上层的字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": ok,
        "state": state,
        "progress": progress,
        "lock_held": lock_held,
        "stalled": stalled,
        "run_date": compact,
        "error": error,
    }


def _is_stalled(raw: dict[str, Any]) -> bool:
    """判断 RUNNING 的进度是否已超时卡住。

    功能：`updated_at` 是契约规定的 UTC 文本；超过 `PROGRESS_STALL_SECONDS`
          没更新即判 STALLED。解析失败按「未卡住」处理并在上层保持原状态。
    参数：
        raw: 进度文件原文。
    返回：
        True 表示卡住。
    异常：无（ValueError 内部消化）。
    副作用：无。
    """
    if str(raw.get("overall_status", "NOT_STARTED")) != "RUNNING":
        return False
    updated = raw.get("updated_at")
    if not isinstance(updated, str):
        return False
    try:
        stamp = datetime.strptime(updated, config.DATETIME_FORMAT_UTC).replace(tzinfo=UTC)
    except ValueError:
        return False
    return (datetime.now(tz=UTC) - stamp).total_seconds() > PROGRESS_STALL_SECONDS


def read_run_progress(run_compact: str | None = None) -> dict[str, Any]:
    """读复盘进度文件（UI 唯一进度来源，绝不读 SQLite 猜进度）。

    功能：严格按 cli-contracts.md §9.1 读取；文件不存在 = NOT_STARTED，
          不得显示成失败，也不得凭库里数据推测。
    参数：
        run_compact: 进度目录的紧凑日期串（跑批日），缺省取服务器当日。
            注意：进度文件按**跑批日**定位，不是按数据日——契约 §9.1 规定落点是
            `data/outputs/<YYYYMMDD>/`，那个日期是「哪一天跑的」，不是「数据到哪天」。
    返回：
        {"ok": bool, "state": str, "progress": dict|None,
         "lock_held": bool, "stalled": bool, "run_date": str, "error": str|None}。
        state ∈ {"NOT_STARTED", "RUNNING", "SUCCESS", "FAILED",
                 "STALLED", "MALFORMED"}。
    异常：无（内部消化）。
    副作用：只读一个 JSON 文件与一次 .lock 存在性检查，绝不改文件。
    """
    compact = run_compact or today_compact()
    out_dir = config.OUTPUTS_DIR / compact
    progress_path = out_dir / "run_progress.json"
    lock_held = (out_dir / ".lock").is_file()

    if not progress_path.is_file():
        return _progress_payload(
            ok=True,
            state="NOT_STARTED",
            progress=None,
            lock_held=lock_held,
            stalled=False,
            compact=compact,
            error=None,
        )

    try:
        raw = json.loads(progress_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _progress_payload(
            ok=False,
            state="MALFORMED",
            progress=None,
            lock_held=lock_held,
            stalled=False,
            compact=compact,
            error=f"进度文件不可解析：{exc}",
        )

    stalled = _is_stalled(raw)
    return _progress_payload(
        ok=True,
        state="STALLED" if stalled else str(raw.get("overall_status", "NOT_STARTED")),
        progress=raw,
        lock_held=lock_held,
        stalled=stalled,
        compact=compact,
        error=None,
    )


def read_gaps_files() -> dict[str, Any]:
    """列出数据整理层留下的 gaps_<日期>.json 文件。

    功能：只报「有哪些日期的缺口文件」，不解析内容、不补零。
    参数：无。
    返回：
        {"ok": bool, "dates": [紧凑日期串...], "dir": str, "error": str|None}，按日期升序。
    异常：无（内部消化）。
    副作用：只读目录项。
    说明：gaps_*.json 由数据整理员写入 data_hub/（不是 trade_data/）。
          2026-12-11 实测 data_hub/ 下 35 份，trade_data/ 下 0 份。
    """
    hub = config.DATA_HUB_DIR
    if not hub.is_dir():
        return {"ok": False, "dates": [], "dir": str(hub), "error": "data_hub 目录不存在"}
    try:
        # 只收 gaps_<8位日期>.json；同时存在的 gaps_financial_<日期>.json 属另一类缺口，
        # 日期串不是 _ 后第一段，直接 split 会错位，故用正则精确取尾部 8 位数字。
        dates = sorted(
            m.group(1)
            for p in hub.glob("gaps_*.json")
            if (m := _GAPS_STEM_RE.fullmatch(p.stem)) is not None
        )
    except OSError as exc:
        return {"ok": False, "dates": [], "dir": str(hub), "error": f"列 gaps 失败：{exc}"}
    return {"ok": True, "dates": dates, "dir": str(hub), "error": None}


def collect_snapshot() -> dict[str, Any]:
    """汇总一次页面需要的全部来源，供模板一次渲染。

    功能：把上面各读取函数的结果打包成一个不可变的只读快照字典。
          每个子结果都带 ok 标记，模板据此决定显示数据还是空态。
    参数：无。
    返回：
        {
          "as_of": 数据日（带横线），= bar 最新交易日；读不到才回退服务器当日,
          "as_of_compact": 数据日（紧凑）,
          "as_of_source": "bar" | "server"，说明上方数据日从哪来,
          "as_of_error": 回退原因（source="server" 时非 None）,
          "run_date": 跑批日（带横线），进度文件按此定位，= 服务器当日,
          "run_date_compact": 跑批日（紧凑）,
          "account": read_accounts 结果,
          "caliber": read_caliber 结果,
          "bar": read_bar_coverage 结果,
          "row_counts": read_table_row_counts 结果,
          "trade_meta": read_trade_data_meta 结果,
          "progress": read_run_progress 结果,
          "gaps": read_gaps_files 结果,
          "stages": 七阶段名元组,
        }
        两个日期必须分开：as_of 回答「数据到哪天」，run_date 回答「哪一天跑批」。
        用户 2026-12-12 拍板看板默认显示 12-09（bar 最新交易日），而进度文件
        按契约 §9.1 落在 data/outputs/<跑批日>/，两者不同日是常态，不可混用。
    异常：无（全部子调用内部消化异常）。
    副作用：只读库与若干文件；不写任何东西。
    """
    latest = read_bar_latest_date()
    as_of = str(latest["date"])
    run_compact = today_compact()
    return {
        "as_of": as_of,
        # 数据日已是 YYYY-MM-DD，转紧凑只需去掉横线，不再第二次取时钟，
        # 避免跨零点时 as_of 与 as_of_compact 指向不同日。
        "as_of_compact": as_of.replace("-", ""),
        "as_of_source": latest["source"],
        "as_of_error": latest["error"],
        "run_date": today_dashed(),
        "run_date_compact": run_compact,
        "account": read_accounts(),
        "caliber": read_caliber(),
        "bar": read_bar_coverage(),
        "row_counts": read_table_row_counts(),
        "trade_meta": read_trade_data_meta(),
        "progress": read_run_progress(run_compact),
        "gaps": read_gaps_files(),
        "stages": STAGE_NAMES,
    }
