"""强制清仓判定（ST / 退市整理）：三个账户共用的第 0 步风控。

功能：
    每交易日扫全部持仓，命中即当日清仓。本模块**只做判定、不碰数据库**，
    取数一律走 `DataPort`，因此 `traders/` 下仍然没有 `import csv` / `import sqlite3`
    （宪章「依赖倒置」与 `test_plugin_boundary.py` 的静态扫描都要求）。

    为什么单独一个模块而不写在 `traders/base.py` 里：
    `base.py` 已 594 行，贴着契约 §五 Q-23 的 600 行上限。本轮只许在
    `apply_stops()` 里加一处调用，**不许为腾地方重构 base**（派工硬边界），
    所以判定正文放这里，base 那边只留一句 `check_force_exit(...)`。

三条口径（全部来自 `docs/决策/拍板记录_20261207_Q38.md`）：
    1. **确认 0 日**：当日发现即出指令，不做连续 N 日确认。
    2. **执行价 = 触发当日该票收盘价**（§3.4）。这是全手册唯一的「当日成交」口径，
       **不是 bug，别改**——实盘 20:30 才知情、不可能按 15:00 收盘价成交，本项仅
       在模拟盘口径下成立。
    3. **触发日停牌**（当日无 K 线）时不得用前一日收盘价凑，降级为「复牌后首个
       交易日收盘价」，并在 `reason` 写明停牌事实；`deferred` 仍为 `False`。

参数：无（模块级常量与函数）。
返回：无。
异常：无。
副作用：无（只读数据端口）。
"""

from __future__ import annotations

from typing import Any

from stockgroup.account.models import (
    CLOSE_REASON_DELIST,
    CLOSE_REASON_ST,
    OP_TYPE_STOP_LOSS,
    Holding,
)
from stockgroup.traders.ports import DataPort
from stockgroup.traders.types import ExitDecision

# 触发来源名，进报告与 `ExitDecision.source`
SOURCE_FORCE_ST: str = "强制-ST"
SOURCE_FORCE_DELIST: str = "强制-退市"

# `delist_phase` 的「未进入退市整理」取值集合。
# **不能直接判真值**：字符串 `'0'` 在 Python 里是真值，直接判会把整池剔光
# （同一个坑 `leftlong.py:323-326`、`right.py:406-409`、`rightlong.py:234-237`
# 三处注释已记录）。
DELIST_ABSENT_VALUES: tuple[str, ...] = ("", "0")


def build_pool_index(pool: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把当日股票池按 `code` 建成索引。

    功能：
        一次取池、多次查表，避免为每只持仓各取一次池（持仓最多 9 只，
        取 9 次池是 9 次重复 IO）。缺 `code` 的行直接跳过（无法建索引）。

    参数：
        pool: `data.pool(as_of)` 的返回，每项含 `code` / `name` / `st` / `delist_phase`。

    返回：`code -> 池行` 的字典；`pool` 为空时返回空字典。

    异常：无。

    副作用：无（纯计算）。
    """
    index: dict[str, dict[str, Any]] = {}
    for item in pool:
        code = str(item.get("code", "") or "").strip()
        if not code:
            continue
        index[code] = item
    return index


def check_force_exit(
    holding: Holding,
    as_of_text: str,
    pool_index: dict[str, dict[str, Any]],
    bars: list[dict[str, Any]],
) -> ExitDecision | None:
    """判一只持仓是否该强制清仓。

    功能：
        按 Q-38 拍板判定：`st == 1` 或 `delist_phase` 非 `''`/`'0'` 即触发，
        **0 确认日**，执行价取触发当日该票收盘价，`deferred=False`。
        两个条件同时命中时记「退市」优先（退市后果更重，且退市股必然同时带 ST 标记，
        记退市更能反映真实原因）。

        **代码不在池内时不判定**：若实现层的 `pool()` 按 `tradable=1` 过滤，
        戴帽股会被剔出池，此时查不到 `st` 就无从判定，返回 None 而不是猜。
        这一语义缺口已登记在 W54 回执，等架构师确认 `pool()` 是否含非可交易行。

    参数：
        holding: 在手持仓。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        pool_index: `build_pool_index()` 的返回。
        bars: 该持仓截至 `as_of_text` 的日 K（末根最新）。

    返回：
        命中的 `ExitDecision`；未命中或无法判定时 None。

    异常：无（字段缺失按「未触发」处理，不抛）。

    副作用：无（只读，不写库）。
    """
    row = pool_index.get(holding.code)
    if row is None:
        return None
    # st 可能是 int 1 或 str '1'，且可能为 None；统一按「取不到当 0」处理
    try:
        st_flag = int(row.get("st", 0) or 0)
    except (TypeError, ValueError):
        st_flag = 0
    delist_text = str(row.get("delist_phase", "") or "").strip()
    delist_hit = delist_text not in DELIST_ABSENT_VALUES
    st_hit = st_flag == 1
    if not st_hit and not delist_hit:
        return None

    # 当日是否停牌：末根 K 线的交易日不等于 as_of 即视为当日无行情。
    # 数据源未提供 trade_date 字段时按「末根即当日」处理（假实现常见），不据此判停牌。
    today = bars[-1] if bars else None
    today_date = str(today.get("trade_date", "") or "") if today is not None else ""
    suspended = bool(today_date) and today_date != as_of_text

    name = str(row.get("name", "") or holding.name)
    if delist_hit:
        source = SOURCE_FORCE_DELIST
        close_reason = CLOSE_REASON_DELIST
        fact = f"delist_phase={delist_text}"
    else:
        source = SOURCE_FORCE_ST
        close_reason = CLOSE_REASON_ST
        fact = f"st={st_flag}"

    if suspended or today is None:
        # 停牌降级：不得用前一日收盘价凑（Q-38 §3.4 配套约束 3）
        price_cents: int | None = None
        reason = (
            f"当日简称 {name}，{fact}，强制清仓；触发日停牌（最近一根 K 线 "
            f"{today_date or '无'}，非 {as_of_text}），执行价降级为复牌后首个交易日收盘价"
        )
    else:
        price_cents = int(today["close_cents"])
        reason = f"当日简称 {name}，{fact}，强制清仓；执行价取触发当日收盘价（Q-38 模拟盘口径）"

    return ExitDecision(
        code=holding.code,
        source=source,
        op_type=OP_TYPE_STOP_LOSS,
        price_cents=price_cents,
        exec_date=as_of_text,
        # 强制清仓不延到次日——这是本项与甲/乙/吊灯的根本区别（Q-38 §3.4）
        deferred=False,
        reason=reason,
        close_reason=close_reason,
    )


def force_exit_map(
    holdings: list[Holding],
    as_of_text: str,
    data: DataPort,
) -> dict[str, ExitDecision]:
    """算当日所有持仓的强制清仓判定，按代码索引返回。

    功能：
        给 `TraderBase.apply_stops` 的第 0 步用：一次取池、一次按需取 K 线，
        返回 `code -> ExitDecision`，基类只做一次字典查找即可，不在基类里
        堆判定代码（`base.py` 已贴 600 行上限）。

        **只为命中的持仓取 K 线**：池里 thousands 行、持仓最多 9 只，
        先按 `pool` 判 `st`/`delist_phase` 再取 K 线，避免为空转的持仓做 IO。

    参数：
        holdings: 在手持仓列表（可能是三个账户的全部持仓）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        data: 只读数据端口（`DataPort`）。

    返回：`code -> ExitDecision` 的字典；没有命中时返回空字典。

    异常：无（取池失败由实现层决定；这里不吞也不另抛）。

    副作用：无（只读，不写库）。
    """
    if not holdings:
        return {}
    pool_index = build_pool_index(data.pool(as_of_text))
    decisions: dict[str, ExitDecision] = {}
    for holding in holdings:
        row = pool_index.get(holding.code)
        if row is None or not _is_hit(row):
            continue
        # 只取末根：执行价用当日收盘，停牌判定用末根交易日是否等于 as_of
        bars = data.bars(holding.code, as_of_text, 1)
        decision = check_force_exit(holding, as_of_text, pool_index, bars)
        if decision is not None:
            decisions[holding.code] = decision
    return decisions


def _is_hit(row: dict[str, Any]) -> bool:
    """判一行池数据是否命中 ST / 退市整理。

    功能：
        把「取字段 + 判空 + 防字符串 `'0'` 真值坑」收在一处，
        避免 `force_exit_map` 与 `check_force_exit` 各写一遍判法而漂移。

    参数：
        row: 池里的一行（含 `st` / `delist_phase`）。

    返回：True 表示应强制清仓，False 表示不触发。

    异常：无（字段缺失或类型异常一律按「未触发」处理）。

    副作用：无（纯计算）。
    """
    try:
        st_flag = int(row.get("st", 0) or 0)
    except (TypeError, ValueError):
        st_flag = 0
    delist_text = str(row.get("delist_phase", "") or "").strip()
    return st_flag == 1 or delist_text not in DELIST_ABSENT_VALUES


__all__ = [
    "DELIST_ABSENT_VALUES",
    "SOURCE_FORCE_DELIST",
    "SOURCE_FORCE_ST",
    "build_pool_index",
    "check_force_exit",
    "force_exit_map",
]
