"""收盘后的日终写：棘轮峰值刷新与 stopcount 三线计数刷新（契约 §三/§四）。

功能：
    两个写路径函数都在 `trader --commit` / `run --commit` 的落库段之后调用：

    1. `refresh_ratchet`：对每个在手持仓取当日收盘价，**只有创新高**才按
       `RATCHET_UPDATE_SQL`（带 `peak_close_cents < :peak_cents` 天然只上不下）更新
       `ratchet` 的峰值、峰值日与吊灯线（`chandelier_cents(新峰值, ATR14)`，
       ATR 取 `config.ATR_WINDOW + 1 = 15` 根，与 `buy_quotes` 初值同口径，裁定 Q-5）。
       未创新高不写（含不更新 `updated_at`）；停牌跳过；`ratchet` 行缺失跳过、**不新建**。

    2. `refresh_stopcount`：对每个持仓的三条线（止损价 / 颈线 / 吊灯）各自独立计数——
       当日收盘严格低于该线 → `below_days + 1` 且 `last_date = 当日`；收盘站回线上 →
       `below_days = 0` 且 `last_date = 当日`；线价为 0（不设该线）该行不动；停牌跳过、
       **不推进 `last_date`**（裁定 Q-7）；`stopcount` 行缺失跳过并记 `"missing"`，不抛、不新建。

    3. `refresh_neckline`：右长（rightlong）每日把在手持仓的 `neckline_cents` 刷成当日
       MA60（`rightlong.ma60_neckline_cents`，不棘轮、不足 60 根按 0），必须在
       `refresh_stopcount` 之前调用（2026-12-31 裁定 #4）。

    判定侧 `traders/base.py::_pending_stop_line` 仍从 3 根 bars 现算，本模块**只维护表**，
    不动判定路径；两条路径在同一日对同一持仓必须给出同一结果（契约 §4.2 第 4 条）。

参数：无（模块级只定义常量与纯函数）。

返回：无。

异常：
    `ValueError`: 吊灯线计算的峰值非正（`ratchet.chandelier_cents` 的既有校验）。
    `sqlite3.OperationalError` / `sqlite3.IntegrityError`: 由 SQLite 抛出，本模块不吞。

副作用：写 `ratchet` / `stopcount` 两表（一个 `BEGIN IMMEDIATE` 事务内），并只读行情。

依据：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md` §三、§四；
      `docs/决策/裁定_20261218_每日写库缺口Q1Q9与实现派工.md`（Q-5/Q-6/Q-7/Q-8）；
      `data-model.md` §2.4（ratchet）、§2.5（stopcount）。
"""

from __future__ import annotations

from typing import Any

from stockgroup import config
from stockgroup.account.models import (
    LINE_CHANDELIER,
    LINE_NECKLINE,
    LINE_STOP_PRICE,
    LINE_TYPES,
    Holding,
)
from stockgroup.account.ratchet import (
    RATCHET_UPDATE_SQL,
    chandelier_cents,
    is_new_peak,
)
from stockgroup.traders import rules
from stockgroup.traders.rightlong import _MA60_WINDOW, _atr14, ma60_neckline_cents

# 刷新 stopcount 用的 UPDATE：唯一主键是 (code, account_id, line_type)
STOPCOUNT_UPDATE_SQL: str = (
    "UPDATE stopcount SET below_days = ?, last_date = ?, updated_at = ?"
    " WHERE code = ? AND account_id = ? AND line_type = ?"
)

# 每日刷新右长颈线价（MA60）用的 UPDATE：按 (code, account_id) 定位持仓行
NECKLINE_UPDATE_SQL: str = (
    "UPDATE holding SET neckline_cents = ?, updated_at = ?"
    " WHERE code = ? AND account_id = ?"
)


def _today_close_cents(port: Any, code: str, as_of_text: str) -> int | None:
    """取某票当日收盘价（分）；当日无 K 线（停牌）返回 None。

    功能：
        `HubDataPort.bars` 在停牌日会返回更早的一根，所以必须比对末根
        `trade_date == as_of_text`，不能拿「非空列表」当「今日有行情」。

    参数：
        port: 行情端口（只读 `bar`）。
        code: 6 位股票代码。
        as_of_text: 当日 `'YYYY-MM-DD'`。

    返回：
        当日收盘价（分）；停牌或无行情返回 None。

    异常：
        `KeyError` / `TypeError`: 行情行缺字段（数据坏，不吞）。

    副作用：只读行情（SQLite 查询）。
    """
    bars = port.bars(code, as_of_text, 1)
    if not bars:
        return None
    if str(bars[-1]["trade_date"]) != as_of_text:
        return None
    return int(bars[-1]["close_cents"])


def refresh_ratchet(
    conn: Any,
    account_id: str,
    holdings: list[Holding],
    port: Any,
    as_of_text: str,
    now_utc: str,
) -> list[dict[str, Any]]:
    """按当日收盘价刷新该账户各持仓的棘轮峰值与吊灯线（只上不下）。

    功能：
        逐持仓：取当日收盘价（停牌跳过）→ 读 `ratchet` 行（无行跳过、不新建）→
        `is_new_peak(close, peak)` 为真才取 15 根 bars 算 ATR14 →
        `chandelier_cents = chandelier_cents(close, atr14)` →
        `conn.execute(RATCHET_UPDATE_SQL, {...})`。未创新高**不写任何列**
        （含不更新 `updated_at`），否则「哪天真正刷新过」会被每天抹掉。

    参数：
        conn: 已打开的连接（`PRAGMA foreign_keys = ON` 由 `db.connect` 置）。
        account_id: 账户标识（`rightlong` / `leftlong` / `right`）。
        holdings: 该账户在手持仓（`load_holdings` 的返回）。
        port: 行情端口（取收盘价与 ATR14）。
        as_of_text: 当日 `'YYYY-MM-DD'`。
        now_utc: 写库时刻 `'YYYY-MM-DD HH:MM:SS'`（UTC）。

    返回：
        刷新回执列表：每个创新高写入的行一条 `{"code", "old_peak_cents",
        "new_peak_cents", "chandelier_cents", "peak_date", "account_id"}`；
        未创新高/停牌/无行的持仓不出回执。无写入时返回空列表。

    异常：
        `ValueError`: 峰值非正（`chandelier_cents` 的既有校验）。
        `sqlite3.IntegrityError` / `sqlite3.OperationalError`: 由 SQLite 抛出，本模块不吞。

    副作用：
        写 `ratchet` 表（仅创新高的行），一个 `BEGIN IMMEDIATE` 事务；只读行情。
    """
    receipts: list[dict[str, Any]] = []
    # 事务边界：BEGIN IMMEDIATE 先拿写锁，失败整体回滚，不留下半更新的棘轮
    conn.execute("BEGIN IMMEDIATE")
    try:
        for holding in holdings:
            close_cents = _today_close_cents(port, holding.code, as_of_text)
            if close_cents is None:
                continue
            row = conn.execute(
                "SELECT peak_close_cents FROM ratchet WHERE code = ? AND account_id = ?",
                (holding.code, account_id),
            ).fetchone()
            if row is None:
                continue
            old_peak = int(row[0])
            if not is_new_peak(close_cents, old_peak):
                continue
            # ATR 与买入日初值同口径：15 根（ATR_WINDOW + 1），裁定 Q-5
            bars = port.bars(holding.code, as_of_text, config.ATR_WINDOW + 1)
            atr_cents = _atr14(bars)
            new_chandelier = chandelier_cents(close_cents, atr_cents)
            conn.execute(
                RATCHET_UPDATE_SQL,
                {
                    "peak_cents": close_cents,
                    "peak_date": as_of_text,
                    "chandelier_cents": new_chandelier,
                    "updated_at": now_utc,
                    "code": holding.code,
                    "account_id": account_id,
                },
            )
            receipts.append(
                {
                    "code": holding.code,
                    "account_id": account_id,
                    "old_peak_cents": old_peak,
                    "new_peak_cents": close_cents,
                    "chandelier_cents": new_chandelier,
                    "peak_date": as_of_text,
                }
            )
    except Exception:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return receipts


def refresh_neckline(
    conn: Any,
    account_id: str,
    holdings: list[Holding],
    port: Any,
    as_of_text: str,
    now_utc: str,
) -> list[dict[str, Any]]:
    """把右长在手持仓的颈线价刷成当日 MA60（2026-12-31 裁定 #4，不棘轮）。

    功能：
        只对 rightlong 账户生效（左长颈线是买入日定下的区间最低收盘×0.98，
        右交不设颈线，均不动）。逐持仓取截至当日的 60 根日 K，用
        rightlong.ma60_neckline_cents（与候选层同一函数）算出当日颈线价；
        当日无 K 线（停牌）跳过、不推进（与 Q-7 同口径）；不足 60 根按契约
        neckline_cents = 0（不设线）。不取历史最大、不棘轮。
        **同步回写内存里的 holding.neckline_cents**，因为调用方紧接着的
        refresh_stopcount 用的是同一批 Holding 对象，不改内存会仍按旧颈线计数。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识（仅 rightlong 生效，其余直接返回空列表）。
        holdings: 该账户在手持仓（load_holdings 的返回）。
        port: 行情端口（取日 K 收盘）。
        as_of_text: 当日 'YYYY-MM-DD'。
        now_utc: 写库时刻 'YYYY-MM-DD HH:MM:SS'（UTC）。

    返回：
        回执列表：每个颈线值有变化的持仓一条 {"code", "account_id",
        "old_neckline_cents", "new_neckline_cents", "neckline_n"}；
        停牌或值未变的持仓不出回执。

    异常：
        sqlite3.IntegrityError / sqlite3.OperationalError: 由 SQLite 抛出，本模块不吞。

    副作用：
        写 holding.neckline_cents（一个 BEGIN IMMEDIATE 事务）并改内存中的
        holding.neckline_cents；只读行情。
    """
    receipts: list[dict[str, Any]] = []
    if account_id != "rightlong":
        return receipts
    # 事务边界：与 refresh_ratchet / refresh_stopcount 同款，BEGIN IMMEDIATE
    conn.execute("BEGIN IMMEDIATE")
    try:
        for holding in holdings:
            bars = port.bars(holding.code, as_of_text, _MA60_WINDOW)
            if not bars or str(bars[-1]["trade_date"]) != as_of_text:
                # 停牌或当日无行情：不刷新、不把颈线抹成 0（Q-7）
                continue
            old_neckline = holding.neckline_cents
            new_neckline = ma60_neckline_cents(bars)
            # 内存对象同步：后续 refresh_stopcount 读的是同一批 Holding
            holding.neckline_cents = new_neckline
            if new_neckline == old_neckline:
                continue
            conn.execute(
                NECKLINE_UPDATE_SQL,
                (new_neckline, now_utc, holding.code, account_id),
            )
            receipts.append(
                {
                    "code": holding.code,
                    "account_id": account_id,
                    "old_neckline_cents": old_neckline,
                    "new_neckline_cents": new_neckline,
                    "neckline_n": len(bars),
                }
            )
    except Exception:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return receipts


def refresh_stopcount(
    conn: Any,
    account_id: str,
    holdings: list[Holding],
    port: Any,
    as_of_text: str,
    now_utc: str,
) -> list[dict[str, Any]]:
    """按当日收盘价刷新该账户各持仓的三条线连续跌破计数（写 `stopcount` 表）。

    功能：
        每持仓三条线各自独立判定（不得合并成一个计数）：
        止损价 = `holding.stop_price_cents`、颈线 = `holding.neckline_cents`、
        吊灯 = `rules.chandelier_line_cents(holding, conn)`（高于含费成本才算 live）。
        - 线价 ≤ 0（该线不设）：该行 `below_days` 与 `last_date` 都不动；
        - 停牌（当日无 K 线）：跳过、不推进 `last_date`（裁定 Q-7）；
        - 收盘严格低于线 → `below_days + 1`、`last_date = 当日`；
        - 收盘站回线上 → `below_days = 0`、`last_date = 当日`；
        - 该线 `stopcount` 行缺失：跳过并记 `{"skipped": "missing"}`，不抛、不新建
          （新建只归 `account/settle_buys.py::_insert_stopcount`）。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        holdings: 该账户在手持仓。
        port: 行情端口（取当日收盘价）。
        as_of_text: 当日 `'YYYY-MM-DD'`。
        now_utc: 写库时刻 `'YYYY-MM-DD HH:MM:SS'`（UTC）。

    返回：
        逐线回执列表：每次 UPDATE 一条 `{"code", "account_id", "line_type",
        "old_below_days", "new_below_days", "last_date"}`；行缺失记
        `{"code", "account_id", "line_type", "skipped": "missing"}`；
        线价 ≤ 0 或停牌的线不出回执。

    异常：
        `sqlite3.IntegrityError` / `sqlite3.OperationalError`: 由 SQLite 抛出，本模块不吞。

    副作用：
        写 `stopcount` 表（一个 `BEGIN IMMEDIATE` 事务）；只读行情与 `ratchet` 表。
    """
    receipts: list[dict[str, Any]] = []
    # 事务边界：与 refresh_ratchet 同款，BEGIN IMMEDIATE 后整段提交/回滚
    conn.execute("BEGIN IMMEDIATE")
    try:
        for holding in holdings:
            close_cents = _today_close_cents(port, holding.code, as_of_text)
            if close_cents is None:
                continue
            # 三条线的线价按 LINE_TYPES 顺序排列：止损价 / 颈线 / 吊灯
            limits: dict[str, int] = {
                LINE_STOP_PRICE: holding.stop_price_cents,
                LINE_NECKLINE: holding.neckline_cents,
                LINE_CHANDELIER: rules.chandelier_line_cents(holding, conn),
            }
            for line_name in LINE_TYPES:
                limit_cents = limits[line_name]
                if limit_cents <= 0:
                    # 该线不设：不是「收盘站回线上」，不得把计数清零或推进 last_date
                    continue
                row = conn.execute(
                    "SELECT below_days FROM stopcount"
                    " WHERE code = ? AND account_id = ? AND line_type = ?",
                    (holding.code, account_id, line_name),
                ).fetchone()
                if row is None:
                    receipts.append(
                        {
                            "code": holding.code,
                            "account_id": account_id,
                            "line_type": line_name,
                            "skipped": "missing",
                        }
                    )
                    continue
                old_below = int(row[0])
                # 收盘严格低于线才累加；站回线上即归零（data-model.md §2.5）
                new_below = old_below + 1 if close_cents < limit_cents else 0
                conn.execute(
                    STOPCOUNT_UPDATE_SQL,
                    (
                        new_below,
                        as_of_text,
                        now_utc,
                        holding.code,
                        account_id,
                        line_name,
                    ),
                )
                receipts.append(
                    {
                        "code": holding.code,
                        "account_id": account_id,
                        "line_type": line_name,
                        "old_below_days": old_below,
                        "new_below_days": new_below,
                        "last_date": as_of_text,
                    }
                )
    except Exception:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return receipts
