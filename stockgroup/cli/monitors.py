"""次日条件监控段的生产（`monitors` 载荷，契约 §2.1/§2.2）。

功能：
    2026-12-31 裁定 #4 起逐线分行：每个在手持仓最多产出 4 行，固定顺序
    `止损价 → 颈线 → 吊灯 → 5%线`，每行 9 键（含 `trigger_status`）。线价取自：
    止损价 = `holding.stop_price_cents`、颈线 = `holding.neckline_cents`、
    吊灯 = `traders.rules.chandelier_line_cents(holding, conn)`、
    5% 线 = `holding.hard_stop_line_cents()`；线价 ≤ 0 的行不出。
    `trigger_status` 只作展示：前三线按甲规则（连续 `config.STOP_CONFIRM_DAYS`
    日收盘低于该线，与 `traders/base.py::_pending_stop_line` 共用
    `stop_line_streak`），5% 线按乙规则（当日 `low_cents <= five_line_cents`）。
    `monitors` 不参与 `settle-orders` 成交判定、不进 carry、不进结算。

    历史口径（2026-12-17 每持仓一行 8 键、`effective_stop_line` 取 max）已作废，
    本模块不再调 `rules.effective_stop_line`。

参数：无（模块级只定义常量与纯函数）。

返回：无。

异常：
    `ValueError`: 拿不到 bars / 当日 low 时抛出（fail-closed：不得把「取不到」
    当「未触发」静默写假状态）。

副作用：只读数据库（每个持仓查一次 `ratchet` 表）；只读调用方传入的 bars/low 取数函数。

依据：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md` §2.1/§2.2；
      `docs/决策/裁定_20261231_分档与监控口径对齐.md` #4。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from stockgroup import config
from stockgroup.account.models import SIDE_SELL, Holding
from stockgroup.traders import rules
from stockgroup.traders.base import stop_line_streak

# 条件监控的固定触发规则文案（契约 §2.1 逐字固定，全角冒号，不许改写）
TRIGGER_RULE: str = (
    "甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）"
)

# 第四值线名：5% 线只用于 monitors 载荷，不落 stopcount 表（契约 D-7c）
LINE_FIVE_PERCENT: str = "5%线"

# trigger_status 的两个取值（契约 §2.1）
STATUS_TRIGGERED: str = "已触发"
STATUS_NOT_TRIGGERED: str = "未触发"

# 取数回调的类型：代码 → 日 K 升序列表 / 当日最低价（分）
BarsOf = Callable[[str], list[dict[str, Any]]]
LowOf = Callable[[str], int | None]


def _status_for_close_line(bars: list[dict[str, Any]], line_cents: int) -> str:
    """按甲规则给出「止损价/颈线/吊灯」三线的触发状态。

    功能：
        与 `traders/base.py::_pending_stop_line` 共用 `stop_line_streak`，
        连续 `config.STOP_CONFIRM_DAYS` 日收盘低于线即「已触发」。

    参数：
        bars: 日 K 升序列表（末根为当日）。
        line_cents: 该行线价（分，须为正）。

    返回：`已触发` 或 `未触发`。

    异常：无。

    副作用：无（纯计算）。
    """
    streak = stop_line_streak(bars, line_cents)
    return (
        STATUS_TRIGGERED if streak >= config.STOP_CONFIRM_DAYS else STATUS_NOT_TRIGGERED
    )


def _row(
    holding: Holding,
    line_cents: int,
    line_type: str,
    five_line_cents: int,
    trigger_status: str,
) -> dict[str, Any]:
    """拼一行 9 键监控项（键集合与顺序与契约 §2.1 一致）。

    功能：只做装箱，不做任何判定与算式。

    参数：
        holding: 在手持仓。
        line_cents: 本行线价（分）。
        line_type: 本行线名（四值之一）。
        five_line_cents: 5% 无条件止损线（分），每行同值。
        trigger_status: `已触发` / `未触发`。

    返回：9 键字典（JSON 序列化后按 sorted 输出见契约 D-8）。

    异常：无。

    副作用：无。
    """
    return {
        "code": holding.code,
        "name": holding.name,
        "side": SIDE_SELL,
        "line_cents": line_cents,
        "line_type": line_type,
        "five_line_cents": five_line_cents,
        "qty": holding.qty,
        "trigger_rule": TRIGGER_RULE,
        "trigger_status": trigger_status,
    }


def monitors_payload(
    holdings: list[Holding],
    conn: Any | None,
    bars_of: BarsOf | None = None,
    low_of: LowOf | None = None,
) -> list[dict[str, Any]]:
    """把在手持仓装成逐线的 `monitors` 数组（每持仓 0–4 行、每行 9 键）。

    功能：
        逐持仓按固定顺序 `止损价 → 颈线 → 吊灯 → 5%线` 逐线出行：前三线
        `line_cents` 分别取 `holding.stop_price_cents` / `holding.neckline_cents` /
        `rules.chandelier_line_cents(holding, conn)`，线价 ≤ 0 的行不出；
        5% 线行恒出（`line_cents = five_line_cents = holding.hard_stop_line_cents()`）。
        前三线 trigger_status 用 `bars_of(code)`（甲规则），5% 线用
        `low_of(code)`（乙规则）。`conn` 为 None 时吊灯线按 0（不出行）。
        **fail-closed**：`bars_of` / `low_of` 未传、bars 为空、low 为 None 一律抛
        `ValueError`，不得把「拿不到」写成一个假的「未触发」。

    参数：
        holdings: 该账户在手持仓列表（顺序即输出顺序）。
        conn: 只读数据库连接；None 表示取不到吊灯线（按 0 处理）。
        bars_of: 取某代码截至当日的日 K 升序列表（至少 `STOP_CONFIRM_DAYS` 根）。
        low_of: 取某代码当日最低价（分）；无当日行情返回 None。

    返回：
        监控项列表；无持仓返回 `[]`；顺序 = holdings 顺序 × 固定线序。

    异常：
        `ValueError`: `bars_of` / `low_of` 未传，或某持仓的 bars 为空 / low 为 None。
        `ValueError`: 含费成本价非正（`hard_stop_line_cents` 的既有校验）。

    副作用：只读数据库（每个持仓查一次 `ratchet` 表）；只读调用方传入的回调。
    """
    if bars_of is None or low_of is None:
        raise ValueError(
            "monitors_payload 缺少 bars_of / low_of：拿不到 bars 不得当未触发"
        )
    rows: list[dict[str, Any]] = []
    for holding in holdings:
        five_line_cents = holding.hard_stop_line_cents()
        chandelier_cents = rules.chandelier_line_cents(holding, conn)
        # 三条收盘线：线价 ≤ 0（不设）的行不出
        close_lines: tuple[tuple[str, int], ...] = (
            ("止损价", holding.stop_price_cents),
            ("颈线", holding.neckline_cents),
            ("吊灯", chandelier_cents),
        )
        close_bars: list[dict[str, Any]] | None = None
        for line_type, line_cents in close_lines:
            if line_cents <= 0:
                continue
            if close_bars is None:
                close_bars = bars_of(holding.code)
                if not close_bars:
                    raise ValueError(
                        f"{holding.code} 取不到日 K，无法判定{line_type}触发状态"
                    )
            rows.append(
                _row(
                    holding,
                    line_cents,
                    line_type,
                    five_line_cents,
                    _status_for_close_line(close_bars, line_cents),
                )
            )
        # 第四行：5% 线（乙规则，当日 low <= five_line）
        low_cents = low_of(holding.code)
        if low_cents is None:
            raise ValueError(
                f"{holding.code} 取不到当日 low_cents，无法判定5%线触发状态"
            )
        rows.append(
            _row(
                holding,
                five_line_cents,
                LINE_FIVE_PERCENT,
                five_line_cents,
                STATUS_TRIGGERED
                if low_cents <= five_line_cents
                else STATUS_NOT_TRIGGERED,
            )
        )
    return rows
