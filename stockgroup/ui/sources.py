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
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.account.ledger import sell_cost_deduction
from stockgroup.data import csvio
from stockgroup.errors import ContractError

# ---------- 常量：全部取自 config，不在本模块重复写死 ----------

# 进度文件轮询超时：契约规定 updated_at 距今超过该秒数且仍在 RUNNING 即「疑似中断」
PROGRESS_STALL_SECONDS: int = 1800

# gaps 文件名的严格形状：gaps_<8位日期>，不含 gaps_financial_<日期> 等派生缺口
_GAPS_STEM_RE = re.compile(r"gaps_(\d{8})")

# 八阶段名：逐字取 cli-contracts.md §9.1，不许改写（2026-12-29 起邮件阶段移出 run）
STAGE_NAMES: tuple[str, ...] = (
    "采集行情",
    "派生层生产",
    "派生层灌库",
    "数据门禁",
    "选股",
    "交易员决策",
    "全轮校验",
    "报告",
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
        return {
            "ok": False,
            "kinds": {},
            "total_rows": 0,
            "error": f"读取 bar 失败：{exc}",
        }
    return {"ok": True, "kinds": kinds, "total_rows": total, "error": None}


def _latest_daily_trade_date(conn: sqlite3.Connection) -> str | None:
    """取 bar 表 kind='daily' 的最新交易日，走 trade_date 索引倒序取首行。

    功能：`SELECT MAX(trade_date) FROM bar WHERE kind='daily'` 在
          (kind, code, trade_date) 唯一索引上无法直接取 MAX，会扫全表
          （2026-12-21 实测真库 2,901,056 行耗时 20.3 s，首页要调两次 → 40 s）。
          改用 idx_bar_trade_date 倒序取第一行 daily，实测 0.24 s，结果同口径。
    参数：
        conn: 已打开的只读连接。
    返回：
        "YYYY-MM-DD" 字符串；bar 无 daily 行时返回 None。
    异常：无（sqlite3.Error 由调用方的 try 块统一消化）。
    副作用：只读查询，不写盘。
    说明：仅当库里确有 idx_bar_trade_date 时才强制走该索引；索引缺失（老库、
          sqlite 重建表）时退回 MAX 全表查询，保证结果仍正确。
    """
    has_index = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_bar_trade_date'"
    ).fetchone()
    if has_index:
        row = conn.execute(
            "SELECT trade_date FROM bar INDEXED BY idx_bar_trade_date "
            "WHERE kind = 'daily' ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT MAX(trade_date) FROM bar WHERE kind = 'daily'"
        ).fetchone()
    if row and row[0]:
        return str(row[0])
    return None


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
    副作用：只读打开数据库一次，走 idx_bar_trade_date 倒序取首行，不做全表扫描。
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
            row = (_latest_daily_trade_date(conn),)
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


# ---------- 「更新数据」判定：最近交易日与是否可更新（需求 2026-12-29） ----------

# A 股收盘时刻（本机时间整点 15:00）：不早于该时刻才算「已收盘」
MARKET_CLOSE_HOUR: int = 15

# 本机固定东八区（国内单机，不读系统时区），与 hubbuild/meta.py 的 LOCAL_TZ 同口径
LOCAL_TZ: timezone = timezone(timedelta(hours=8))

# 交易日探针用的指数代码：上证综指；腾讯带前缀映射取 fetch.INDEX_TX，不在此重复写死
PROBE_INDEX_CODE: str = "000001"

# 探针取多少根指数日K：最长假期（春节约 9 天）加缓冲，60 根足够回看最近交易日
PROBE_KLINE_DAYS: int = 60

# 探针来源标识：回执与 basis 里写明依据是腾讯指数日K
PROBE_SOURCE: str = "tencent_index_kline"


def now_local() -> datetime:
    """取本机当前时刻（固定东八区）。

    功能：判定函数的默认时钟来源，与 today_dashed 的「本机时间」口径一致，
          但固定东八区偏移，不读系统时区（国内单机运行）。
    参数：无。
    返回：带 +08:00 时区的当前时刻。
    异常：无。
    副作用：只读系统时钟。
    """
    return datetime.now(LOCAL_TZ)


def _is_dashed_date(text: str) -> bool:
    """判断字符串是否为规范的 YYYY-MM-DD 真实日期。

    功能：供判定纯函数与行情源探针过滤日期字段：格式不规范或日期不存在
          （如 2026-02-30）一律判 False，不靠长度硬猜。
    参数：
        text: 待校验的日期串。
    返回：合法时为 True，否则 False。
    异常：无（解析失败转成 False）。
    副作用：无（纯函数）。
    """
    try:
        parsed = datetime.strptime(text, config.DATE_FORMAT_DASHED)
    except (TypeError, ValueError):
        return False
    return parsed.strftime(config.DATE_FORMAT_DASHED) == text


def probe_trading_days() -> dict[str, Any]:
    """用腾讯指数日K探针取真实交易日列表，作为交易日与当日日K是否已出的唯一依据。

    功能：走 `stockgroup.data.fetch.fetch_kline`（腾讯前复权日K，与行情采集同一
          取数方式，两域名兜底加重试）取上证综指最近 `PROBE_KLINE_DAYS` 根日K，
          把每根的 day 当作「那一天是交易日且已收出日K」的事实依据。
          不看星期、不写死假日表、不用库内 bar 判交易日。
    参数：无。
    返回：
        {"ok": bool, "days": 升序日期串列表, "source": "tencent_index_kline",
         "symbol": 带前缀指数代码, "error": 中文原因|None, "detail": 技术详情|None}。
    异常：无（取数失败在返回值里体现为 ok=False）。
    副作用：发起一次 HTTPS 请求（失败时按 fetch 的重试规则重试）。
    """
    from stockgroup.data import fetch

    symbol = fetch.INDEX_TX[PROBE_INDEX_CODE]
    try:
        bars = fetch.fetch_kline(symbol, days=PROBE_KLINE_DAYS)
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "days": [],
            "source": PROBE_SOURCE,
            "symbol": symbol,
            "error": "行情源暂时不可达，判不出最近交易日，请稍后再试。",
            "detail": f"腾讯指数日K取数失败：{exc!r}",
        }
    days = sorted(
        {
            str(bar.get("day") or "")
            for bar in bars
            if _is_dashed_date(str(bar.get("day") or ""))
        }
    )
    if not days:
        return {
            "ok": False,
            "days": [],
            "source": PROBE_SOURCE,
            "symbol": symbol,
            "error": "行情源没有返回可用的交易日数据，判不出最近交易日，请稍后再试。",
            "detail": f"腾讯指数日K返回 0 根有效日K（symbol={symbol}）",
        }
    return {
        "ok": True,
        "days": days,
        "source": PROBE_SOURCE,
        "symbol": symbol,
        "error": None,
        "detail": None,
    }


def read_daily_latest_date() -> dict[str, Any]:
    """只读取库 bar 表 kind='daily' 的最新交易日，供「是否可更新」比较。

    功能：与 `read_bar_latest_date` 的差别：看板数据日读不到时回退服务器当日，
          这里不回退——库没 daily 行就是 None（按需求 §一.3 视为可更新），
          库读失败就是 ok=False，绝不编一个日期出来比较。
    参数：无（路径取 config.DB_PATH）。
    返回：
        {"ok": bool, "date": "YYYY-MM-DD"|None, "error": 中文原因|None,
         "detail": 技术详情|None}。
    异常：无（内部消化）。
    副作用：只读打开数据库一次（mode=ro），走 idx_bar_trade_date 倒序取首行。
    """
    if not config.DB_PATH.is_file():
        return {
            "ok": True,
            "date": None,
            "error": None,
            "detail": "数据库文件不存在，视为库内没有 daily 行",
        }
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            latest = _latest_daily_trade_date(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "date": None,
            "error": "暂时读不到库里的最新交易日，请稍后再试。",
            "detail": f"读取 bar 最新交易日失败：{exc!r}",
        }
    return {"ok": True, "date": latest, "error": None, "detail": None}


def _update_check_payload(
    *,
    ok: bool,
    can_update: bool,
    latest_trade_date: str | None,
    db_latest_date: str | None,
    basis: dict[str, Any] | None,
    error: str | None,
    detail: str | None = None,
) -> dict[str, Any]:
    """拼「是否可更新」的返回体，各分支字段一次写齐，避免写法走样。

    功能：can_update 恒为 bool、两个日期字段显式给值；失败时 can_update=False
          且 latest_trade_date=None，前端据此走失败提示，不会被误当成
          「已完成 <日期>」（需求 §三 A-05）。
    参数：
        ok: 判定是否成功。
        can_update: 是否可更新。
        latest_trade_date: 最近交易日或 None。
        db_latest_date: 库 bar daily 最新交易日或 None。
        basis: 判定依据字典或 None。
        error: 给人看的中文失败原因或 None。
        detail: 技术详情（只进日志，不进响应体）。
    返回：可直接 JSON 序列化的字典。
    异常：无。
    副作用：无（纯函数）。
    """
    payload: dict[str, Any] = {
        "ok": ok,
        "can_update": can_update,
        "latest_trade_date": latest_trade_date,
        "db_latest_date": db_latest_date,
        "basis": basis,
        "error": error,
    }
    if detail is not None:
        payload["detail"] = detail
    return payload


def _resolve_latest_trade_date(
    local_now: datetime, days: list[str]
) -> tuple[str | None, dict[str, Any]]:
    """从行情源给出的交易日列表里取「最近交易日」，并给出判定依据。

    功能：按需求 §一.2 与未决问题 Q-2 的双条件：今天是交易日、已过 15:00
          （含 15:00）且行情源已有今天日K → 最近交易日 = 今天；否则 → 今天之前
          最近的一个交易日。三个条件缺一即退到上一个交易日（例如盘中腾讯已有
          当日未收盘的日K，「已过 15:00」不成立，仍取上一个交易日）。
    参数：
        local_now: 东八区当前时刻。
        days: 行情源给出的交易日（升序、已去重）。
    返回：(最近交易日或 None, 判定依据字典)。
    异常：无。
    副作用：无（纯函数）。
    """
    today = local_now.date().isoformat()
    closed = (local_now.hour, local_now.minute) >= (MARKET_CLOSE_HOUR, 0)
    today_is_trade_day = today in days
    today_bar_ready = today_is_trade_day and closed
    earlier = [item for item in days if item < today]
    latest: str | None
    if today_bar_ready:
        latest = today
    else:
        latest = earlier[-1] if earlier else None
    basis: dict[str, Any] = {
        "today": today,
        "today_is_trade_day": today_is_trade_day,
        "closed": closed,
        "today_bar_ready": today_bar_ready,
        "source_latest_trade_date": days[-1] if days else None,
    }
    return latest, basis


def decide_update(
    now: datetime,
    db_latest_date: str | None,
    trading_days: Sequence[str],
) -> dict[str, Any]:
    """判定「现在该不该更新数据」，纯函数：不读盘、不联网、不取时钟。

    功能：需求 §一.3 / §三 A-01 的判定口径：库 bar daily 最新交易日等于或新于
          最近交易日 → 已是最新，can_update=False；库最新早于最近交易日 →
          可更新；库内没有 daily 行（db_latest_date 为 None）→ 可更新；
          判不出最近交易日 → ok=False 的失败。交易日与「当日是否已收出日K」
          全部来自入参 trading_days（由 probe_trading_days 给出，可被测试替身注入）。
    参数：
        now: 当前时刻；带时区的按东八区换算，不带时区的按东八区本地时刻理解。
        db_latest_date: 库 bar daily 最新交易日，"YYYY-MM-DD" 或 None。
        trading_days: 行情源给出的交易日列表（任意顺序，函数内去重排序）。
    返回：
        {"ok", "can_update", "latest_trade_date", "db_latest_date", "basis", "error"}。
    异常：无。
    副作用：无（纯函数）。
    """
    local_now = (
        now.astimezone(LOCAL_TZ)
        if now.tzinfo is not None
        else now.replace(tzinfo=LOCAL_TZ)
    )
    days = sorted({str(item) for item in trading_days if _is_dashed_date(str(item))})
    latest, basis = _resolve_latest_trade_date(local_now, days)
    if latest is None:
        return _update_check_payload(
            ok=False,
            can_update=False,
            latest_trade_date=None,
            db_latest_date=db_latest_date,
            basis=basis,
            error="行情源没有给出今天之前的交易日，判不出最近交易日。",
        )
    if db_latest_date is not None and not _is_dashed_date(db_latest_date):
        return _update_check_payload(
            ok=False,
            can_update=False,
            latest_trade_date=latest,
            db_latest_date=db_latest_date,
            basis=basis,
            error="库里最新交易日的日期格式异常，无法比较。",
        )
    can_update = db_latest_date is None or db_latest_date < latest
    return _update_check_payload(
        ok=True,
        can_update=can_update,
        latest_trade_date=latest,
        db_latest_date=db_latest_date,
        basis=basis,
        error=None,
    )


def _failed_check(
    now_text: str,
    db_latest_date: str | None,
    basis: dict[str, Any] | None,
    error: str,
    detail: str,
) -> dict[str, Any]:
    """拼判定失败的返回体（带 now 与只进日志的技术详情）。

    功能：读库失败与行情源不可达两条失败分支共用，保证失败形态一致：
          ok=False、can_update=False、latest_trade_date=None、error 是一句人话。
    参数：
        now_text: 东八区当前时刻的 ISO 文本。
        db_latest_date: 已读到的库最新交易日或 None。
        basis: 判定依据或 None。
        error: 给人看的中文原因。
        detail: 技术详情（由调用方写日志，不进响应体）。
    返回：可直接序列化的字典。
    异常：无。
    副作用：无。
    """
    payload = _update_check_payload(
        ok=False,
        can_update=False,
        latest_trade_date=None,
        db_latest_date=db_latest_date,
        basis=basis,
        error=error,
        detail=detail,
    )
    payload["now"] = now_text
    return payload


def check_update() -> dict[str, Any]:
    """只读判定「现在该不该更新数据」，供首页「更新数据」按钮的检查态调用。

    功能：需求 §一.2/§一.3 的编排入口：取本机时刻 → 只读取库 bar daily 最新交易日
          → 调行情源探针取真实交易日 → 交给纯函数 decide_update 出结论。
          读库失败先返回（不联网）；源不可达返回 ok=False 的失败形态（A-05）。
    参数：无。
    返回：
        {"ok", "can_update", "latest_trade_date", "db_latest_date", "now",
         "basis", "error"}；失败时另带 detail（技术详情，由调用方转日志）。
    异常：无（读库、取数失败均在返回值里体现）。
    副作用：只读打开数据库一次（如有）；访问一次行情源。
    """
    now = now_local()
    now_text = now.isoformat(timespec="seconds")
    db = read_daily_latest_date()
    if not db.get("ok"):
        return _failed_check(
            now_text,
            None,
            None,
            str(db.get("error") or "暂时读不到库里的最新交易日，请稍后再试。"),
            str(db.get("detail") or "读取库内最新交易日失败"),
        )
    raw_db_date = db.get("date")
    db_latest = str(raw_db_date) if raw_db_date else None
    probe = probe_trading_days()
    if not probe.get("ok"):
        return _failed_check(
            now_text,
            db_latest,
            {"source": probe.get("source"), "symbol": probe.get("symbol")},
            str(
                probe.get("error") or "行情源暂时不可达，判不出最近交易日，请稍后再试。"
            ),
            str(probe.get("detail") or "行情源探针失败"),
        )
    payload = decide_update(now, db_latest, list(probe.get("days") or []))
    payload["now"] = now_text
    return payload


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


def watchlist_state(
    db_path: Path | None = None,
) -> tuple[str, int, str | None, str | None]:
    """读派生层库 valuation_watchlist 表的现数，给出三态判定。

    功能：只一条 SQL `SELECT COUNT(*), MAX(as_of) FROM valuation_watchlist`，
          库文件不存在 / 表不存在 / sqlite3.Error 都归 missing，库可开且表可读
          再按行数 0 与非 0 分 empty 与 ok。
    参数：
        db_path: 派生层库路径；缺省取 config.HUB_DB_PATH（data/stockgroup_hub.db）。
    返回：
        (state, rows, as_of, error)：state 为 "ok" | "empty" | "missing"；
        rows 为行数（missing 时 0）；as_of 为 MAX(as_of)（无则 None）；
        error 为 missing 的真实原因串（其余态 None）。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开库一次，不建表、不写入。
    """
    path = config.HUB_DB_PATH if db_path is None else db_path
    if not path.is_file():
        return "missing", 0, None, f"库不存在：{path} 文件不存在"
    try:
        conn = _open_readonly(path)
        try:
            row = conn.execute(
                "SELECT COUNT(*), MAX(as_of) FROM valuation_watchlist"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return "missing", 0, None, f"读取 valuation_watchlist 失败：{exc}"
    count = int(row[0] or 0) if row is not None else 0
    as_of = row[1] if row is not None else None
    if count == 0:
        return "empty", 0, as_of, None
    return "ok", count, as_of, None


def read_watchlist_summary() -> dict[str, Any]:
    """读「观察名单」现数，供交易情况页第 08 段三态渲染。

    功能：路径固定取 config.HUB_DB_PATH 的 valuation_watchlist 表（§13.14），
          不读 config.DB_PATH、不拿 data/hub 的 CSV 冒充；结果带 state 与真实错误。
    参数：无（库路径见 watchlist_state）。
    返回：
        {"ok": bool, "state": "ok"|"empty"|"missing", "rows": int,
         "as_of": str|None, "error": str|None}；
        ok 仅表示状态非 missing（empty 也算读到了库）。
    异常：无（sqlite3.Error 内部消化）。
    副作用：只读打开派生层库一次。
    """
    state, rows, as_of, error = watchlist_state()
    return {
        "ok": state != "missing",
        "state": state,
        "rows": rows,
        "as_of": as_of,
        "error": error,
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
    """读行情层的 meta.json（根目录经 config.trade_data_root() 裁决）。

    功能：给出采集层的真实交付事实（只数、最新日、fail、快照缺口）。
    参数：无。
    返回：
        {"ok": bool, "meta": dict|None, "error": str|None}。
    异常：无（内部消化）。
    副作用：只读一个 JSON 文件。
    """
    meta_path = config.trade_data_root() / "meta.json"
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
        stamp = datetime.strptime(updated, config.DATETIME_FORMAT_UTC).replace(
            tzinfo=UTC
        )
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
    # 派生层根按 hub 开关裁决：program 读自产 data/hub，legacy 读 BOT 只读区
    hub = config.hub_root()
    if not hub.is_dir():
        return {
            "ok": False,
            "dates": [],
            "dir": str(hub),
            "error": "data_hub 目录不存在",
        }
    try:
        # 只收 gaps_<8位日期>.json；同时存在的 gaps_financial_<日期>.json 属另一类缺口，
        # 日期串不是 _ 后第一段，直接 split 会错位，故用正则精确取尾部 8 位数字。
        dates = sorted(
            m.group(1)
            for p in hub.glob("gaps_*.json")
            if (m := _GAPS_STEM_RE.fullmatch(p.stem)) is not None
        )
    except OSError as exc:
        return {
            "ok": False,
            "dates": [],
            "dir": str(hub),
            "error": f"列 gaps 失败：{exc}",
        }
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
          "watchlist": read_watchlist_summary 结果（派生层库 valuation_watchlist 三态）,
          "stages": 八阶段名元组,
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
        "watchlist": read_watchlist_summary(),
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
        return {
            "ok": False,
            "rows": [],
            "price_date": None,
            "error": f"数据库不存在：{config.DB_PATH}",
        }
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            # 全局最新 daily 交易日：与 read_bar_latest_date 同口径，保证各票同日可比
            latest = _latest_daily_trade_date(conn)
            # 该日各票收盘价（整数分）；缺失的票不进 prices，渲染侧显示 null
            prices: dict[str, int] = {}
            if latest is not None:
                for bar_row in conn.execute(
                    "SELECT code, close_cents FROM bar "
                    "WHERE kind = 'daily' AND trade_date = ?",
                    (latest,),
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
        return {
            "ok": False,
            "rows": [],
            "price_date": None,
            "error": f"读取持仓明细失败：{exc}",
        }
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
        rows.append(
            {
                "code": code,
                "account_id": account_id,
                "account_name": config.ACCOUNT_TRADER_NAMES.get(
                    account_id, trader or ""
                ),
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
            }
        )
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
        return {
            "ok": False,
            "rows": [],
            "dates": [],
            "error": f"数据库不存在：{config.DB_PATH}",
        }
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            # 最近 6 个交易日（含 as_of 当日，若当日非交易日则自然前移）
            dates = [
                str(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT trade_date FROM trade WHERE trade_date <= ? "
                    "ORDER BY trade_date DESC LIMIT 6",
                    (as_of,),
                )
            ]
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
        return {"ok": False, "rows": [], "dates": [], "error": f"读取成交失败：{exc}"}
    fields = (
        "id",
        "account_id",
        "code",
        "name",
        "side",
        "qty",
        "price_raw_cents",
        "cost_total_cents",
        "net_proceeds_cents",
        "fee_cents",
        "tax_cents",
        "trade_date",
        "op_type",
        "reason",
        "close_reason",
    )
    return {
        "ok": True,
        "rows": [dict(zip(fields, row)) for row in raw],
        "dates": dates,
        "error": None,
    }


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
        return {
            "ok": False,
            "as_of": as_of,
            "main": {},
            "m1_mode": {},
            "pool": None,
            "funnel": None,
            "error": error,
        }
    main, m1_mode = payload.get("main") or {}, payload.get("m1_mode") or {}
    funnel_raw = payload.get("funnel")
    funnel = _normalize_funnel(funnel_raw) if isinstance(funnel_raw, list) else None
    return {
        "ok": True,
        "as_of": payload.get("as_of", as_of),
        "main": {key: main.get(key) for key in ("A", "B", "C", "D", "sum")},
        "m1_mode": {
            key: m1_mode.get(key)
            for key in ("full", "lite", "none", "none_no_source", "none_suspended")
        },
        "pool": payload.get("pool"),
        "funnel": funnel,
        "error": None,
    }


def read_screen_a(as_of: str) -> dict[str, Any]:
    """读当日全量明细里 tier_main 为 A 的标的，按 CSV 原序返回 code/name。

    功能：只读 data/outputs/<compact>/全量明细_<compact>.csv，取 code/name/tier_main
          三列，tier_main 去首尾空白后等于 "A" 的行按文件原序收进 rows；
          缺文件、缺列或解析失败时 ok=False，error 写原因，不猜数、不回退别的来源。
    参数：
        as_of: 形如 "2026-12-31" 的带横线交易日。
    返回：
        {"ok": bool, "as_of": str, "rows": [{"code": str, "name": str}, ...],
         "error": str|None}；rows 只含 code/name 两键，顺序与 CSV 一致。
    异常：无（文件读取与列契约异常内部消化为 ok=False）。
    副作用：只读一个 CSV 文件，不写盘。
    """
    compact = _compact_of(as_of)
    path = config.OUTPUTS_DIR / compact / f"全量明细_{compact}.csv"
    if not path.is_file():
        return {"ok": False, "as_of": as_of, "rows": [], "error": f"文件不存在：{path}"}
    try:
        header = list(csvio.read_header(path))
        for required in ("code", "name", "tier_main"):
            if required not in header:
                raise ContractError(f"全量明细缺列 {required}")
        rows = [
            {"code": row["code"], "name": row["name"]}
            for row in csvio.read_csv(path, header)
            if row["tier_main"].strip() == "A"
        ]
    except (ContractError, OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "as_of": as_of, "rows": [], "error": str(exc)}
    return {"ok": True, "as_of": as_of, "rows": rows, "error": None}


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
        layers.append(
            {
                "stage": item.get("stage"),
                "in": item.get("in"),
                "out": item.get("out"),
                "dropped": item.get("dropped"),
                "reasons": reasons,
            }
        )
    return layers


# 当日结论字段：逐字取 trader_<id>_<d>.json 的键，不改写成别名
_TRADER_SUMMARY_KEYS: tuple[str, ...] = (
    "as_of",
    "total_asset_cents",
    "principal_cents",
    "profit_cum_cents",
    "profit_cum_pct",
    "profit_day_cents",
    "profit_day_pct",
    "cash_cents",
    "market_value_cents",
    "candidate_count",
)


def _structure_line_cents(item: dict[str, Any]) -> int | None:
    """取候选的结构线价（整数分）：缺键或非整数一律 None，不补值、不重算。

    功能：从交易员产物的 candidates 条目里原样取 structure_line_cents，
          只接受真正的整数（bool 不算整数金额），其余一律 None；
          旧产物没有该键时也返回 None，绝不从 structure_cents 反推。
    参数：
        item: trader 产物 candidates 数组里的一个字典条目。
    返回：
        整数分价格；缺键、None 或非整数时返回 None。
    异常：无。
    副作用：无（纯函数）。
    """
    value = item.get("structure_line_cents")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def read_trader_plans(as_of: str) -> dict[str, Any]:
    """读三位交易员的当日结论与次日挂单：卖出按离场类型、买入按计划。

    功能：解析三份 `trader_<id>_<d>.json`（id 取 config.ACCOUNT_IDS），
          抽出当日结论摘要与次日挂单；卖出单保留 op_type/close_reason，
          买入单保留完整 plan；候选裁到 code/name/tier/structure_line_cents
          四列（结构线价缺键或非整数按 None，不补值、不重算）；
          某份缺失只在对应条目里记 error，不影响其余。
    参数：
        as_of: 形如 "2026-12-11" 的带横线交易日。
    返回：
        {"ok": bool, "traders": [...], "error": str|None}；
        每个 trader 条目含 trader_id/ok/trader/as_of/summary/sell_orders/
        buy_orders/candidates/error；candidates 只裁到
        code/name/tier/structure_line_cents 四列；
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
            traders.append(
                {
                    "trader_id": trader_id,
                    "ok": False,
                    "error": error,
                    "summary": {},
                    "sell_orders": [],
                    "buy_orders": [],
                    "candidates": [],
                }
            )
            continue
        any_ok = True
        sell_orders, buy_orders = [], []
        # 候选只保留代码/名称/档位/结构线价四列，供界面「A 档清单」按 tier 过滤，
        # 正文不进页面；结构线价缺键或非整数一律 None，不补值、不重算
        candidates = [
            {
                "code": item.get("code"),
                "name": item.get("name"),
                "tier": item.get("tier"),
                "structure_line_cents": _structure_line_cents(item),
            }
            for item in (payload.get("candidates") or [])
            if isinstance(item, dict)
        ]
        # 卖出单按 op_type/close_reason 记，买入单按 plan 记，其余方向不收录
        for order in payload.get("orders") or []:
            if str(order.get("side")) == "卖出":
                sell_orders.append(
                    {
                        key: order.get(key)
                        for key in (
                            "code",
                            "name",
                            "op_type",
                            "close_reason",
                            "qty",
                            "price_cents",
                            "exec_date",
                            "deferred",
                            "reason",
                        )
                    }
                )
            elif str(order.get("side")) == "买入":
                buy_orders.append(
                    {
                        key: order.get(key)
                        for key in (
                            "code",
                            "name",
                            "plan",
                            "qty",
                            "price_cents",
                            "exec_date",
                            "deferred",
                            "reason",
                        )
                    }
                )
        traders.append(
            {
                "trader_id": trader_id,
                "ok": True,
                "trader": payload.get("trader"),
                "as_of": payload.get("as_of"),
                "summary": {key: payload.get(key) for key in _TRADER_SUMMARY_KEYS},
                "sell_orders": sell_orders,
                "buy_orders": buy_orders,
                "candidates": candidates,
                "error": None,
            }
        )
    return {
        "ok": any_ok,
        "traders": traders,
        "error": None if any_ok else "三位交易员计划均未落盘",
    }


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
        return {
            "ok": False,
            "as_of": as_of,
            "generated_at": None,
            "items": [],
            "error": f"当日门禁明细未落盘：{error}",
        }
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
        return {
            "ok": False,
            "points": [],
            "error": f"净值序列尚未落库：数据库不存在（{config.DB_PATH}）",
        }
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
        return {"ok": False, "points": [], "error": f"净值序列尚未落库：{exc}"}
    if not raw:
        return {"ok": False, "points": [], "error": "净值序列尚未落库"}
    points: list[dict[str, Any]] = []
    for item in raw:
        total_asset = int(item[1])
        principal = int(item[2])
        # 本金为 0 只可能是库被人改坏；此时不编造百分比，整段报不可算
        if principal <= 0:
            return {
                "ok": False,
                "points": [],
                "error": "净值序列尚未落库：本金合计为 0，无法计算净值",
            }
        nav = (Decimal(total_asset) / Decimal(principal) - 1) * 100
        nav_text = f"{nav.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%"
        points.append(
            {
                "date": str(item[0]),
                "total_asset_cents": total_asset,
                "nav_pct": nav_text,
            }
        )
    return {"ok": True, "points": points, "error": None}


# ---------- 按日只读：当日三账户资产与持仓（快照优先，缺快照退回流水回放） ----------

# 成交流水的方向字面量：与迁移 003 的 CHECK 取值逐字一致，改动即与库内数据脱钩
_SIDE_BUY: str = "买入"

# 失败原因里每类最多列几笔：全列会把页面撑宽，超出的只报总数
_REASON_MAX_ITEMS: int = 3


def _portfolio_failure(target: str, error: str) -> dict[str, Any]:
    """构造「当日取不到数」的统一返回体。

    功能：把日期非法、库不存在、表缺失等失败收敛成同一形状，调用方不必逐种
          错误分支处理；失败时账户与持仓均为空列表、合计与差额为 None，
          绝不编造数字占位。
    参数：
        target: 请求的交易日 `'YYYY-MM-DD'`。
        error: 中文失败原因，直接面向用户展示。
    返回：与 `read_portfolio_on` 同结构、`ok=False` 的字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": False,
        "date": target,
        "accounts": [],
        "holdings": [],
        "totals": None,
        "available_dates": [],
        "replay_mismatch_cents": None,
        "error": error,
    }


def _portfolio_accounts(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
    """读三账户的标识、交易员名与本金。

    功能：按 `config.ACCOUNT_IDS` 的固定顺序返回，保证页面账户列恒为
          右长 / 左长 / 右侧，不随库内插入顺序漂移；本金取 account 的真实值，
          不在本模块写死 20 万元。
    参数：
        conn: 已打开（只读）的连接。
    返回：`[(account_id, trader, principal_cents), ...]`；库里缺某账户时该行缺席。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无（只读查询）。
    """
    raw = conn.execute("SELECT id, trader, principal_cents FROM account").fetchall()
    found = {str(row[0]): (str(row[0]), str(row[1]), int(row[2])) for row in raw}
    return [found[item] for item in config.ACCOUNT_IDS if item in found]


def _portfolio_dates(conn: sqlite3.Connection) -> list[str]:
    """列出「能出数」的日期：有净值快照或有成交的交易日。

    功能：给调用方一份可点选的日期清单，免得页面猜哪天有数据；升序且去重。
          只列这两类日期而不列全部行情日——有行情不等于有账。
    参数：
        conn: 已打开（只读）的连接。
    返回：`['YYYY-MM-DD', ...]`；两表都空时为空列表。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    raw = conn.execute(
        "SELECT trade_date FROM equity_curve UNION SELECT trade_date FROM trade "
        "ORDER BY trade_date"
    ).fetchall()
    return [str(row[0]) for row in raw]


def _portfolio_snapshots(
    conn: sqlite3.Connection, target: str
) -> dict[str, tuple[int, int, int]]:
    """读指定交易日的净值快照（真快照优先的那一路）。

    功能：只取 `equity_curve` 当日行，账户 → (现金, 市值, 总资产)，全为整数分；
          当日无快照返回空字典，由调用方退回流水回放。
    参数：
        conn: 已打开（只读）的连接。
        target: 交易日 `'YYYY-MM-DD'`。
    返回：`{account_id: (cash_cents, market_value_cents, total_asset_cents)}`。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    raw = conn.execute(
        "SELECT account_id, cash_cents, market_value_cents, total_asset_cents "
        "FROM equity_curve WHERE trade_date = ?",
        (target,),
    ).fetchall()
    return {str(row[0]): (int(row[1]), int(row[2]), int(row[3])) for row in raw}


def _portfolio_trades(
    conn: sqlite3.Connection, target: str
) -> dict[str, list[tuple[Any, ...]]]:
    """读不晚于指定日的全部成交流水，按账户分组。

    功能：重放对顺序敏感，故显式 `ORDER BY trade_date, id`——与
          `ledger.replay_realized_cents` 的排序口径一致，两处不能各排各的。
    参数：
        conn: 已打开（只读）的连接。
        target: 重放截止日 `'YYYY-MM-DD'`（含当日）。
    返回：`{account_id: [(id, code, name, side, qty, cost_total_cents,
          net_proceeds_cents), ...]}`。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    raw = conn.execute(
        "SELECT id, account_id, code, name, side, qty, cost_total_cents, "
        "net_proceeds_cents FROM trade WHERE trade_date <= ? "
        "ORDER BY trade_date, id",
        (target,),
    ).fetchall()
    grouped: dict[str, list[tuple[Any, ...]]] = {}
    for row in raw:
        grouped.setdefault(str(row[1]), []).append(
            (row[0], str(row[2]), str(row[3]), str(row[4]), int(row[5]), row[6], row[7])
        )
    return grouped


def _portfolio_closes(conn: sqlite3.Connection, target: str) -> dict[str, int]:
    """读指定交易日的个股收盘价（整数分）。

    功能：只取 `kind='daily'`，避免同码的 ETF / 指数行串价；当日没有 bar 的票
          不进字典，取价处据此判 None，绝不回退邻日价或成本价顶替。
    参数：
        conn: 已打开（只读）的连接。
        target: 交易日 `'YYYY-MM-DD'`。
    返回：`{code: close_cents}`。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    raw = conn.execute(
        "SELECT code, close_cents FROM bar WHERE kind = 'daily' AND trade_date = ?",
        (target,),
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in raw}


def _portfolio_holding_table(
    conn: sqlite3.Connection,
) -> dict[str, list[tuple[str, str, int, int]]]:
    """读 `holding` 表的当前持仓，按账户分组。

    功能：仅在「请求日就是库里最新快照日」时作明细的兜底来源——那时
          `holding` 表恰好就是当日状态；历史日期不用它，避免拿今日持仓冒充昔日持仓。
    参数：
        conn: 已打开（只读）的连接。
    返回：`{account_id: [(code, name, qty, cost_total_cents), ...]}`，按代码升序。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    raw = conn.execute(
        "SELECT account_id, code, name, qty, cost_total_cents FROM holding "
        "ORDER BY account_id, code"
    ).fetchall()
    grouped: dict[str, list[tuple[str, str, int, int]]] = {}
    for row in raw:
        grouped.setdefault(str(row[0]), []).append(
            (str(row[1]), str(row[2]), int(row[3]), int(row[4]))
        )
    return grouped


def _portfolio_latest_snapshot(conn: sqlite3.Connection) -> str | None:
    """取 `equity_curve` 里最新的快照日。

    功能：用来判断「请求日是否就是当前状态日」，决定能否用 `holding` 表兜底明细。
    参数：
        conn: 已打开（只读）的连接。
    返回：`'YYYY-MM-DD'` 或 None（无快照）。
    异常：sqlite3.Error 由调用方统一转成 `ok=False`。
    副作用：无。
    """
    row = conn.execute("SELECT MAX(trade_date) FROM equity_curve").fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _replay_account(
    principal_cents: int, rows: list[tuple[Any, ...]]
) -> dict[str, Any]:
    """按流水回放单个账户的现金与剩余持仓。

    功能：现金 = 本金 − Σ买入支出 + Σ卖出净得（`ledger.check_equations` 式④），
          金额列已含手续费与印花税，回放**不再二次扣费**；
          持仓按代码累加买入，卖出用 `ledger.sell_cost_deduction` 扣成本，
          卖到 0 股即出池。金额列为 NULL 的作废成交整行跳过并记入 missing，
          卖出超过当时持有同样记入 missing——两者都让该账户降级为不可用，
          不许把缺笔数当 0 继续算账。
    参数：
        principal_cents: 账户本金（整数分）。
        rows: 该账户按 `trade_date, id` 升序的流水
              `(id, code, name, side, qty, cost_total_cents, net_proceeds_cents)`。
    返回：`{"cash_cents": int, "held": {code: [name, qty, cost_total_cents]},
          "missing": [中文原因, ...]}`；missing 非空即账不可信。
    异常：无（超卖被记为 missing，不抛）。
    副作用：无（纯内存计算）。
    """
    cash = int(principal_cents)
    held: dict[str, list[Any]] = {}
    missing: list[str] = []
    for trade_id, code, name, side, qty, cost_total, proceeds in rows:
        is_buy = side == _SIDE_BUY
        amount = cost_total if is_buy else proceeds
        # 金额列 NULL 的是作废成交：整行不计，但要如实记下，不能当 0 用
        if amount is None:
            column = "cost_total_cents" if is_buy else "net_proceeds_cents"
            missing.append(f"id={trade_id} {side} {code} 缺 {column}")
            continue
        if is_buy:
            cash -= int(amount)
            current = held.get(code)
            if current is None:
                held[code] = [name, int(qty), int(amount)]
            else:
                current[1] += int(qty)
                current[2] += int(amount)
            continue
        # 卖出：净得先入现金，成本按持仓状态扣减（与落库同一函数，避免两套取整）
        cash += int(amount)
        current = held.get(code)
        if current is not None and int(qty) <= current[1]:
            deduct = sell_cost_deduction(current[1], current[2], int(qty))
            current[1] -= int(qty)
            current[2] -= deduct
            # 清仓即出池：不留 0 股，也不留 0 成本
            if current[1] == 0:
                held.pop(code)
            continue
        held_qty = 0 if current is None else int(current[1])
        missing.append(f"id={trade_id} 卖出 {code} {qty} 股超过当时持有 {held_qty} 股")
    return {"cash_cents": cash, "held": held, "missing": missing}


def _holdings_rows(
    account_id: str, held: dict[str, list[Any]], closes: dict[str, int]
) -> tuple[list[dict[str, Any]], list[str]]:
    """把回放出的持仓换算成明细行，并列出缺当日价、算不出市值的票。

    功能：市值 = 股数 × 当日收盘（整数分），浮盈 = 市值 − 成本总额；
          缺价时市值与浮盈为 None（0 是真实价格，不能顶替），并把该票计入
          返回的 unpriced，让账户降级为不可用，而不是给出半截市值。
    参数：
        account_id: 账户标识。
        held: `_replay_account` 返回的 held。
        closes: 当日收盘价字典。
    返回：`(明细行列表, 缺价票列表)`；明细按代码升序。
    异常：无。
    副作用：无。
    """
    rows: list[dict[str, Any]] = []
    unpriced: list[str] = []
    for code in sorted(held):
        name, qty, cost_total = held[code]
        last = closes.get(code)
        market_value = None if last is None else int(qty) * last
        profit = None if market_value is None else market_value - int(cost_total)
        if last is None:
            unpriced.append(f"{code} {name}")
        rows.append(
            {
                "account_id": account_id,
                "code": code,
                "name": name,
                "qty": int(qty),
                "cost_total_cents": int(cost_total),
                "last_cents": last,
                "market_value_cents": market_value,
                "profit_cents": profit,
            }
        )
    return rows, unpriced


def _missing_detail(missing: list[str], unpriced: list[str]) -> str:
    """拼一条给人看的「这个账户为什么出不了数」说明。

    功能：流水缺金额与缺当日价可能同时出现，两者都点名；每类最多列前
          `_REASON_MAX_ITEMS` 条并附总数，避免把整段流水糊到页面上。
    参数：
        missing: 流水缺失原因列表（来自 `_replay_account`）。
        unpriced: 缺当日价的票列表（来自 `_holdings_rows`）。
    返回：中文原因串；两类都空时返回「数据不足」。
    异常：无。
    副作用：无。
    """
    parts: list[str] = []
    if missing:
        head = "、".join(missing[:_REASON_MAX_ITEMS])
        rest = "" if len(missing) <= _REASON_MAX_ITEMS else f" 等 {len(missing)} 笔"
        parts.append(f"流水金额缺失（{head}{rest}）")
    if unpriced:
        head = "、".join(unpriced[:_REASON_MAX_ITEMS])
        rest = "" if len(unpriced) <= _REASON_MAX_ITEMS else f" 等 {len(unpriced)} 只"
        parts.append(f"缺当日收盘价（{head}{rest}）")
    return "；".join(parts) if parts else "数据不足"


def _holding_table_rows(
    account_id: str,
    holding_table: dict[str, list[tuple[str, str, int, int]]],
    closes: dict[str, int],
) -> tuple[list[dict[str, Any]], list[str]]:
    """把 `holding` 表的持仓换算成明细行（兜底用，口径与回放明细一致）。

    功能：市值 = 股数 × 当日收盘，浮盈 = 市值 − 成本总额；缺价时两项为 None
          并计入返回的 unpriced，由调用方决定是否仍然下发。
    参数：
        account_id: 账户标识。
        holding_table: `_portfolio_holding_table` 的结果。
        closes: 当日收盘价字典。
    返回：`(明细行列表, 缺价票列表)`。
    异常：无。
    副作用：无。
    """
    rows: list[dict[str, Any]] = []
    unpriced: list[str] = []
    for code, name, qty, cost_total in holding_table.get(account_id, []):
        last = closes.get(code)
        if last is None:
            unpriced.append(f"{code} {name}")
        market_value = None if last is None else qty * last
        rows.append(
            {
                "account_id": account_id,
                "code": code,
                "name": name,
                "qty": qty,
                "cost_total_cents": cost_total,
                "last_cents": last,
                "market_value_cents": market_value,
                "profit_cents": (
                    None if market_value is None else market_value - cost_total
                ),
            }
        )
    return rows, unpriced


def _build_portfolio(
    target: str,
    accounts: list[tuple[str, str, int]],
    dates: list[str],
    snapshots: dict[str, tuple[int, int, int]],
    trades: dict[str, list[tuple[Any, ...]]],
    closes: dict[str, int],
    holding_table: dict[str, list[tuple[str, str, int, int]]],
    latest_snapshot: str | None,
) -> dict[str, Any]:
    """把快照与流水回放合成按日报表（`read_portfolio_on` 的主体）。

    功能：逐账户定来源——当日有快照取快照（`source='snapshot'`），否则用流水
          回放（`source='replay'`）；流水金额缺失或缺当日收盘价则
          `source='unavailable'` 并在 reason 里点名缺什么，三项金额一律 None。
          持仓明细只下发给「能完整重放」的账户：快照账户若流水不全同样不下发，
          免得用缺笔数的成本冒充真实成本。
          当日同时有快照且账户可完整重放时给出 `replay_mismatch_cents`
          （Σ回放总资产 − Σ快照总资产），一个可比账户都没有则为 None。
    参数：
        target: 交易日。
        accounts: `_portfolio_accounts` 的结果。
        dates: `_portfolio_dates` 的结果。
        snapshots: `_portfolio_snapshots` 的结果。
        trades: `_portfolio_trades` 的结果。
        closes: `_portfolio_closes` 的结果。
        holding_table: `_portfolio_holding_table` 的结果（快照日明细兜底）。
        latest_snapshot: `_portfolio_latest_snapshot` 的结果，用来判断「当日是否当前状态」。
    返回：`read_portfolio_on` 的完整返回体。
    异常：无。
    副作用：无。
    """
    accounts_out: list[dict[str, Any]] = []
    holdings_out: list[dict[str, Any]] = []
    replay_totals: dict[str, int] = {}
    for account_id, trader, principal in accounts:
        replay = _replay_account(principal, trades.get(account_id, []))
        detail, unpriced = _holdings_rows(account_id, replay["held"], closes)
        # 回放总市值：任何一票缺价都算不出来，此时不给「部分市值」
        replay_market = (
            None if unpriced else sum(int(row["market_value_cents"]) for row in detail)
        )
        entry: dict[str, Any] = {
            "account_id": account_id,
            "trader": trader,
            "cash_cents": None,
            "market_value_cents": None,
            "total_asset_cents": None,
            "source": "unavailable",
            "reason": None,
        }
        snapshot = snapshots.get(account_id)
        if snapshot is not None:
            cash, market_value, total = snapshot
            entry.update(
                {
                    "cash_cents": cash,
                    "market_value_cents": market_value,
                    "total_asset_cents": total,
                    "source": "snapshot",
                }
            )
            # 快照本身自足；明细要另算，流水不全或缺价时只在 reason 里说明
            if replay["missing"] or replay_market is None:
                entry["reason"] = "快照有账无明细：" + _missing_detail(
                    replay["missing"], unpriced
                )
                # 兜底：请求日就是库里最新快照日时，holding 表即当日状态，可用它补明细
                if target == latest_snapshot:
                    fallback, fallback_unpriced = _holding_table_rows(
                        account_id, holding_table, closes
                    )
                    if fallback and not fallback_unpriced:
                        holdings_out.extend(fallback)
                        detail_market = sum(
                            int(row["market_value_cents"]) for row in fallback
                        )
                        note = (
                            "明细取自 holding 表（当日为最新快照日，流水缺笔无法重放）"
                        )
                        if detail_market != market_value:
                            note += (
                                f"；明细市值 {detail_market} 分与快照市值 "
                                f"{market_value} 分相差 {detail_market - market_value} 分"
                            )
                        entry["reason"] = note
            else:
                holdings_out.extend(detail)
                replay_totals[account_id] = int(replay["cash_cents"]) + replay_market
            accounts_out.append(entry)
            continue
        if replay["missing"] or replay_market is None:
            entry["reason"] = _missing_detail(replay["missing"], unpriced)
            accounts_out.append(entry)
            continue
        entry.update(
            {
                "cash_cents": int(replay["cash_cents"]),
                "market_value_cents": replay_market,
                "total_asset_cents": int(replay["cash_cents"]) + replay_market,
                "source": "replay",
            }
        )
        holdings_out.extend(detail)
        replay_totals[account_id] = int(replay["cash_cents"]) + replay_market
        accounts_out.append(entry)
    # 合计只在三账户都出数时给：缺一个就报 None，不拿两账户之和冒充总资产
    totals = None
    if len(accounts_out) == len(config.ACCOUNT_IDS) and all(
        item["total_asset_cents"] is not None for item in accounts_out
    ):
        totals = {
            "cash_cents": sum(int(item["cash_cents"]) for item in accounts_out),
            "market_value_cents": sum(
                int(item["market_value_cents"]) for item in accounts_out
            ),
            "total_asset_cents": sum(
                int(item["total_asset_cents"]) for item in accounts_out
            ),
        }
    # 差额只对「当日既有快照、又能完整重放」的账户求和；一个都没有就报 None
    diffs = [
        replay_totals[item] - int(snapshots[item][2])
        for item in replay_totals
        if item in snapshots
    ]
    mismatch = sum(diffs) if diffs else None
    return {
        "ok": True,
        "date": target,
        "accounts": accounts_out,
        "holdings": holdings_out,
        "totals": totals,
        "available_dates": dates,
        "replay_mismatch_cents": mismatch,
        "error": None,
    }


def read_portfolio_on(target: str) -> dict[str, Any]:
    """按指定交易日只读给出三账户现金、持仓市值、总资产与持仓明细。

    功能：
        看板要能回看任意一天「当时有多少钱、拿着什么」，而 `read_holdings_detail`
        只有「当下」一档。本函数按日给一份自足报表：

        - **快照优先**：当日 `equity_curve` 有行就用快照的现金/市值/总资产，
          来源标 `snapshot`，不做二次推算；
        - **缺快照退回回放**：按 `trade` 流水累计到当日（含当日）重放现金与持仓，
          再乘当日 `bar`（`kind='daily'`）收盘价求市值，来源标 `replay`；
        - **快照日明细兜底**：请求日正好是库里最新快照日时，`holding` 表即当日状态，
          流水缺笔无法重放的账户可借它补明细，reason 明写来源与「明细市值与快照
          市值的差额」；历史日期绝不借用，免得拿今日持仓冒充昔日持仓；
        - **算不出就明说**：流水金额列为 NULL 的作废成交、卖出超过持有、某票当日
          无收盘价，任一出现即该账户 `source='unavailable'` 并在 reason 点名，
          现金/市值/总资产为 None，**不补 0、不借邻日价、不用成本价顶替**；
        - **自证**：当日既有快照又能完整重放时，给 `replay_mismatch_cents`，
          用来发现回放口径偏移，而不是让两套算法悄悄分叉。

        金额一律整数分；持仓明细含成本总额、当日价、市值与浮盈。
    参数：
        target: 交易日，形如 `'2026-12-18'`。
    返回：
        `{"ok": bool, "date": str, "accounts": [...], "holdings": [...],
        "totals": dict|None, "available_dates": [...],
        "replay_mismatch_cents": int|None, "error": str|None}`；
        accounts 每项含 account_id/trader/cash_cents/market_value_cents/
        total_asset_cents/source/reason；holdings 每项含 account_id/code/name/
        qty/cost_total_cents/last_cents/market_value_cents/profit_cents。
    异常：无（日期非法、库缺失、表缺失、sqlite3.Error 均转成 `ok=False`）。
    副作用：只读打开数据库一次（`mode=ro`），不写盘。
    """
    # 日期形状先校验：strptime 会顺带拒掉 2026-13-01 这类不存在的日期
    try:
        datetime.strptime(target, config.DATE_FORMAT_DASHED)
    except ValueError:
        return _portfolio_failure(
            target, f"日期格式非法：{target}，应为 YYYY-MM-DD 的真实日期"
        )
    if not config.DB_PATH.is_file():
        return _portfolio_failure(target, f"数据库不存在：{config.DB_PATH}")
    try:
        conn = _open_readonly(config.DB_PATH)
        try:
            accounts = _portfolio_accounts(conn)
            dates = _portfolio_dates(conn)
            snapshots = _portfolio_snapshots(conn, target)
            trades = _portfolio_trades(conn, target)
            closes = _portfolio_closes(conn, target)
            holding_table = _portfolio_holding_table(conn)
            latest_snapshot = _portfolio_latest_snapshot(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return _portfolio_failure(target, f"读取当日资产与持仓失败：{exc}")
    if not accounts:
        return _portfolio_failure(target, "账户表为空：库里没有可出数的账户")
    return _build_portfolio(
        target,
        accounts,
        dates,
        snapshots,
        trades,
        closes,
        holding_table,
        latest_snapshot,
    )
