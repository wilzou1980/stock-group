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
from decimal import ROUND_HALF_UP, Decimal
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


def read_pool_counts() -> dict[str, Any]:
    """读「全池 / 可交易池」的只数（`universe` 与 `tradable_pool` 两表行数）。

    功能：首页「最新行情层交付」区块要给出全池与可交易池两个数，二者只能来自
          库里的 `universe` / `tradable_pool` 两张表；两表可能存在但为空，
          此时如实报 0 行并由渲染层走空态，不拿 `trade_data/meta.json` 的
          `stocks` 冒充当池规模（那是行情层交付口径，不是池口径）。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "universe": int, "tradable": int, "universe_as_of": str|None,
         "tradable_as_of": str|None, "error": str|None}；
        表不存在或库打不开时 ok=False、两个计数为 0、error 写明原因。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开数据库一次，两表各一次 COUNT(*)。
    """
    if not config.DB_PATH.is_file():
        return {
            "ok": False,
            "universe": 0,
            "tradable": 0,
            "universe_as_of": None,
            "tradable_as_of": None,
            "error": "数据库不存在",
        }
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            universe_row = conn.execute(
                "SELECT COUNT(*), MAX(as_of) FROM universe"
            ).fetchone()
            tradable_row = conn.execute(
                "SELECT COUNT(*), MAX(as_of) FROM tradable_pool"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "universe": 0,
            "tradable": 0,
            "universe_as_of": None,
            "tradable_as_of": None,
            "error": f"读取池表失败：{exc}",
        }
    return {
        "ok": True,
        "universe": int(universe_row[0]),
        "tradable": int(tradable_row[0]),
        "universe_as_of": universe_row[1],
        "tradable_as_of": tradable_row[1],
        "error": None,
    }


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


# ---------- W115/W276：界面数据接入的六个只读读取器 ----------


def _compact_of(as_of: str) -> str:
    """把带横线的交易日转成产物文件名用的 8 位紧凑形式。

    功能：统一 `data/outputs/<YYYYMMDD>/<产品>_<YYYYMMDD>.json` 的日期口径，
          避免各处各自 replace 造成文件名对不上。
    参数：
        as_of: 形如 "2026-12-11" 的带横线日期串。
    返回：形如 "20261211" 的紧凑日期串。
    异常：无。
    副作用：无。
    """
    return str(as_of).replace("-", "")


def _read_output_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """只读解析一个产物 JSON 文件，失败时返回错误文本而不抛异常。

    功能：给六个读取器共用的文件读取入口，统一「文件不存在 / 解析失败 / 非对象」
          三种失败形态，六个读取器只管组装字段。
    参数：
        path: 产物 JSON 的绝对路径。
    返回：
        (payload, error)；成功时 payload 为字典、error 为 None；
        失败时 payload 为 None、error 为可读原因。
    异常：无（OSError / JSONDecodeError / UnicodeDecodeError 内部消化）。
    副作用：只读打开一个文件，绝不写盘。
    """
    if not path.is_file():
        return None, f"文件不存在：{path}"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, f"解析失败：{exc}"
    if not isinstance(payload, dict):
        return None, f"文件内容不是 JSON 对象：{path}"
    return payload, None


def read_holdings_detail() -> dict[str, Any]:
    """读持仓明细：holding join account，再取当日收盘价算市值与浮盈亏。

    功能：给出每票的账户名、成本、止损价、颈线与最新价，市值和浮盈亏一律整数分，
          取价日取 bar 表 kind='daily' 的全局 MAX(trade_date)，与看板数据日同口径；
          某票当日无 bar 行时最新价/市值/浮盈亏为 None，不补 0（0 是真实价格）。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "rows": [...], "price_date": "YYYY-MM-DD"|None,
         "error": str|None}；
        rows 每项含 code/account_id/account_name/trader/name/qty/cost_total_cents/
        cost_px_cents/stop_price_cents/neckline_cents/buy_date/last_cents/
        market_value_cents/profit_cents。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开数据库一次，不写盘。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "rows": [], "price_date": None,
                "error": f"数据库不存在：{config.DB_PATH}"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            # 全局最新 daily 交易日：与 read_bar_latest_date 同口径，保证各票同日可比
            latest_row = conn.execute(
                "SELECT MAX(trade_date) FROM bar WHERE kind = 'daily'"
            ).fetchone()
            latest = str(latest_row[0]) if latest_row and latest_row[0] else None
            # 该日各票收盘价（整数分）；缺失的票不进 prices，渲染侧显示 null
            prices: dict[str, int] = {}
            if latest is not None:
                for bar_row in conn.execute(
                    "SELECT code, close_cents FROM bar "
                    "WHERE kind = 'daily' AND trade_date = ?", (latest,)
                ):
                    prices[str(bar_row[0])] = int(bar_row[1])
            raw = conn.execute(
                "SELECT h.code, h.account_id, a.trader, h.name, h.qty, "
                "h.cost_total_cents, h.cost_px_cents, h.stop_price_cents, "
                "h.neckline_cents, h.buy_date FROM holding h "
                "LEFT JOIN account a ON a.id = h.account_id "
                "ORDER BY h.account_id, h.code"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "rows": [], "price_date": None,
                "error": f"读取持仓明细失败：{exc}"}
    rows: list[dict[str, Any]] = []
    for item in raw:
        code, account_id = str(item[0]), str(item[1])
        trader, name = item[2], str(item[3])
        qty, cost_total, cost_px = int(item[4]), int(item[5]), int(item[6])
        stop, neckline, buy_date = int(item[7]), int(item[8]), item[9]
        # 最新价为 None 时市值与浮盈亏也留 None，绝不拿 0 当价格
        last = prices.get(code)
        market_value = None if last is None else qty * last
        profit = None if market_value is None else market_value - cost_total
        rows.append({
            "code": code,
            "account_id": account_id,
            "account_name": config.ACCOUNT_TRADER_NAMES.get(account_id, trader or ""),
            "trader": trader,
            "name": name,
            "qty": qty,
            "cost_total_cents": cost_total,
            "cost_px_cents": cost_px,
            "stop_price_cents": stop,
            "neckline_cents": neckline,
            "buy_date": buy_date,
            "last_cents": last,
            "market_value_cents": market_value,
            "profit_cents": profit,
        })
    return {"ok": True, "rows": rows, "price_date": latest, "error": None}


def read_trades(as_of: str) -> dict[str, Any]:
    """读当日与前 5 个交易日的成交，含方向、离场类型与净额。

    功能：取 trade 表中不晚于 as_of 的最近 6 个不同交易日（当日 + 前 5 个）
          的全部流水，供 UI 展示近期买卖与净额。
    参数：
        as_of: 形如 "2026-12-07" 的带横线交易日。
    返回：
        {"ok": bool, "rows": [...], "dates": [...], "error": str|None}；
        rows 每项含 trade 表 15 个原字段（含 side/op_type/close_reason/
        net_proceeds_cents），dates 为取到的交易日倒序列表。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开数据库一次，不写盘。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "rows": [], "dates": [],
                "error": f"数据库不存在：{config.DB_PATH}"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            # 最近 6 个交易日（含 as_of 当日，若当日非交易日则自然前移）
            dates = [str(row[0]) for row in conn.execute(
                "SELECT DISTINCT trade_date FROM trade WHERE trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT 6", (as_of,)
            )]
            if dates:
                marks = ",".join("?" for _ in dates)
                raw = conn.execute(
                    "SELECT id, account_id, code, name, side, qty, price_raw_cents, "
                    "cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, "
                    "trade_date, op_type, reason, close_reason FROM trade "
                    f"WHERE trade_date IN ({marks}) ORDER BY trade_date DESC, id",
                    dates,
                ).fetchall()
            else:
                raw = []
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "rows": [], "dates": [],
                "error": f"读取成交失败：{exc}"}
    fields = (
        "id", "account_id", "code", "name", "side", "qty", "price_raw_cents",
        "cost_total_cents", "net_proceeds_cents", "fee_cents", "tax_cents",
        "trade_date", "op_type", "reason", "close_reason",
    )
    return {"ok": True, "rows": [dict(zip(fields, row)) for row in raw],
            "dates": dates, "error": None}


def read_screen(as_of: str) -> dict[str, Any]:
    """读当日选股产物：主池四档、m1_mode 三支与两成因、总计数、漏斗六层。

    功能：解析 `data/outputs/<d>/screen_<d>.json`，把主池 A/B/C/D 四档、
          m1_mode 的 full/lite/none 三支与 none_no_source/none_suspended 两成因
          以及总计 pool、funnel 六层（逐层进/出/剔除/成因）如实呈现，
          缺字段留 None，不猜数；funnel 缺键时返回 None，不拿旧日期顶替。
    参数：
        as_of: 形如 "2026-12-11" 的带横线交易日（转紧凑定位产物）。
    返回：
        {"ok": bool, "as_of": str, "main": dict, "m1_mode": dict,
         "pool": int|None, "funnel": list|None, "error": str|None}；
        funnel 每项 {"stage": str, "in": int|None, "out": int|None,
        "dropped": int|None, "reasons": dict[str, int]}；
        文件缺失时 ok=False、main/m1_mode 为空字典、funnel 为 None、error 写明原因。
    异常：无（文件读取内部消化）。
    副作用：只读一个 JSON 文件，不写盘。
    """
    compact = _compact_of(as_of)
    payload, error = _read_output_json(
        config.OUTPUTS_DIR / compact / f"screen_{compact}.json"
    )
    if payload is None:
        return {"ok": False, "as_of": as_of, "main": {}, "m1_mode": {},
                "pool": None, "funnel": None, "error": error}
    main, m1_mode = payload.get("main") or {}, payload.get("m1_mode") or {}
    funnel_raw = payload.get("funnel")
    funnel = _normalize_funnel(funnel_raw) if isinstance(funnel_raw, list) else None
    return {
        "ok": True,
        "as_of": payload.get("as_of", as_of),
        "main": {key: main.get(key) for key in ("A", "B", "C", "D", "sum")},
        "m1_mode": {key: m1_mode.get(key) for key in (
            "full", "lite", "none", "none_no_source", "none_suspended"
        )},
        "pool": payload.get("pool"),
        "funnel": funnel,
        "error": None,
    }


def _normalize_funnel(raw: list[Any]) -> list[dict[str, Any]]:
    """把 screen 产物的 funnel 六层收敛到固定字段形状。

    功能：逐层只保留 stage/in/out/dropped/reasons 五个键，多余键丢弃；
          非字典项丢弃；reasons 只保留整数值，不把字符串或 None 当数量。
    参数：
        raw: screen 产物里的 funnel 原始列表。
    返回：
        规整后的层字典列表；每层缺的计数留 None，不猜数。
    异常：无（纯函数）。
    副作用：无。
    """
    layers: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        reasons_raw = item.get("reasons")
        reasons: dict[str, int] = {}
        if isinstance(reasons_raw, dict):
            for key, value in reasons_raw.items():
                if isinstance(value, int) and not isinstance(value, bool):
                    reasons[str(key)] = value
        layers.append({
            "stage": item.get("stage"),
            "in": item.get("in"),
            "out": item.get("out"),
            "dropped": item.get("dropped"),
            "reasons": reasons,
        })
    return layers


# 当日结论字段：逐字取 trader_<id>_<d>.json 的键，不改写成别名
_TRADER_SUMMARY_KEYS: tuple[str, ...] = (
    "as_of", "total_asset_cents", "principal_cents", "profit_cum_cents",
    "profit_cum_pct", "profit_day_cents", "profit_day_pct", "cash_cents",
    "market_value_cents", "candidate_count",
)


def read_trader_plans(as_of: str) -> dict[str, Any]:
    """读三位交易员的当日结论与次日挂单：卖出按离场类型、买入按计划。

    功能：解析三份 `trader_<id>_<d>.json`（id 取 config.ACCOUNT_IDS），
          抽出当日结论摘要与次日挂单；卖出单保留 op_type/close_reason，
          买入单保留完整 plan；某份缺失只在对应条目里记 error，不影响其余。
    参数：
        as_of: 形如 "2026-12-11" 的带横线交易日。
    返回：
        {"ok": bool, "traders": [...], "error": str|None}；
        每个 trader 条目含 trader_id/ok/trader/as_of/summary/sell_orders/
        buy_orders/candidates/error；candidates 只裁到 code/name/tier 三列；
        三份全缺时 ok=False。
    异常：无（文件读取内部消化）。
    副作用：只读三个 JSON 文件，不写盘。
    """
    compact = _compact_of(as_of)
    traders: list[dict[str, Any]] = []
    any_ok = False
    for trader_id in config.ACCOUNT_IDS:
        payload, error = _read_output_json(
            config.OUTPUTS_DIR / compact / f"trader_{trader_id}_{compact}.json"
        )
        if payload is None:
            traders.append({"trader_id": trader_id, "ok": False, "error": error,
                            "summary": {}, "sell_orders": [], "buy_orders": [],
                            "candidates": []})
            continue
        any_ok = True
        sell_orders, buy_orders = [], []
        # 候选只保留代码/名称/档位三列，供界面「A 档清单」按 tier 过滤，正文不进页面
        candidates = [
            {"code": item.get("code"), "name": item.get("name"), "tier": item.get("tier")}
            for item in (payload.get("candidates") or [])
            if isinstance(item, dict)
        ]
        # 卖出单按 op_type/close_reason 记，买入单按 plan 记，其余方向不收录
        for order in payload.get("orders") or []:
            if str(order.get("side")) == "卖出":
                sell_orders.append({key: order.get(key) for key in (
                    "code", "name", "op_type", "close_reason", "qty",
                    "price_cents", "exec_date", "deferred", "reason"
                )})
            elif str(order.get("side")) == "买入":
                buy_orders.append({key: order.get(key) for key in (
                    "code", "name", "plan", "qty", "price_cents", "exec_date",
                    "deferred", "reason"
                )})
        traders.append({
            "trader_id": trader_id,
            "ok": True,
            "trader": payload.get("trader"),
            "as_of": payload.get("as_of"),
            "summary": {key: payload.get(key) for key in _TRADER_SUMMARY_KEYS},
            "sell_orders": sell_orders,
            "buy_orders": buy_orders,
            "candidates": candidates,
            "error": None,
        })
    return {"ok": any_ok, "traders": traders,
            "error": None if any_ok else "三位交易员计划均未落盘"}


def read_gates(as_of: str) -> dict[str, Any]:
    """读门禁八项明细：runner.py 在门禁阶段落盘的 gates_<d>.json。

    功能：原样透传门禁明细的 as_of/generated_at/items，items 每项保留
          key/label/status(PASS|FAIL|DEFERRED)/message 原文/
          blocks_downstream/stage，缺失时明确写「当日门禁明细未落盘」。
    参数：
        as_of: 形如 "2026-12-11" 的带横线交易日。
    返回：
        {"ok": bool, "as_of": str, "generated_at": str|None,
         "items": [...], "error": str|None}；缺失时 items 为空、error 写明原因。
    异常：无（文件读取内部消化）。
    副作用：只读一个 JSON 文件，不写盘。
    """
    compact = _compact_of(as_of)
    payload, error = _read_output_json(
        config.OUTPUTS_DIR / compact / f"gates_{compact}.json"
    )
    if payload is None:
        return {"ok": False, "as_of": as_of, "generated_at": None, "items": [],
                "error": f"当日门禁明细未落盘：{error}"}
    return {
        "ok": True,
        "as_of": payload.get("as_of", as_of),
        "generated_at": payload.get("generated_at"),
        "items": payload.get("items") or [],
        "error": None,
    }


def read_equity_series() -> dict[str, Any]:
    """读净值序列：equity_curve 逐日快照按交易日聚合成三账户合计曲线。

    功能：读 `equity_curve`（每位交易员每交易日一行），按 `trade_date` 合计
          总资产与本金，给出「相对本金合计」的净值百分比；表空、库不存在或
          表未建时如实返回「净值序列尚未落库」，不拿总资产快照编造时间序列。
          金额一律整数分；百分比用 `Decimal` 算，不经 float、不用内置 `round()`。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "points": [...], "error": str|None}；
        points 每项含 date / total_asset_cents / nav_pct（字符串，如 "-1.23%"），
        按日期升序；ok=False 时 points 为空列表。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开数据库一次，不写盘。
    """
    if not config.DB_PATH.is_file():
        return {"ok": False, "points": [],
                "error": f"净值序列尚未落库：数据库不存在（{config.DB_PATH}）"}
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            # 每个交易日一行：现金与市值先在库内合计，本金合计取 account 真实值
            raw = conn.execute(
                "SELECT e.trade_date, "
                "SUM(e.total_asset_cents), SUM(a.principal_cents) "
                "FROM equity_curve e JOIN account a ON a.id = e.account_id "
                "GROUP BY e.trade_date ORDER BY e.trade_date"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "points": [],
                "error": f"净值序列尚未落库：{exc}"}
    if not raw:
        return {"ok": False, "points": [], "error": "净值序列尚未落库"}
    points: list[dict[str, Any]] = []
    for item in raw:
        total_asset = int(item[1])
        principal = int(item[2])
        # 本金为 0 只可能是库被人改坏；此时不编造百分比，整段报不可算
        if principal <= 0:
            return {"ok": False, "points": [],
                    "error": "净值序列尚未落库：本金合计为 0，无法计算净值"}
        nav = (Decimal(total_asset) / Decimal(principal) - 1) * 100
        nav_text = f"{nav.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%"
        points.append({
            "date": str(item[0]),
            "total_asset_cents": total_asset,
            "nav_pct": nav_text,
        })
    return {"ok": True, "points": points, "error": None}
