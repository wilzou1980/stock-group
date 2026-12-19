"""次日条件监控段的生产（`monitors` 载荷，契约 §2.1/§2.2）。

功能：
    对每个在手持仓产出一行 8 键监控项：有效止损线（`traders/rules.effective_stop_line`）、
    线型、5% 无条件止损线（`Holding.hard_stop_line_cents`）、股数与固定触发规则文案。
    `monitors` 不参与 `settle-orders` 成交判定、不进 carry、不进结算——它只描述
    「次日盘中/收盘时该按什么线监控」，是报告第四段的展示输入。

参数：无（模块级只定义常量与纯函数）。

返回：无。

异常：无（无持仓返回空列表；三线全 0 的持仓不出行）。

副作用：只读数据库（`rules.effective_stop_line` 查一次 `ratchet` 表）。

依据：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md` §二；
      `docs/决策/裁定_20261218_每日写库缺口Q1Q9与实现派工.md`（Q-4 不改 wechat）。
"""

from __future__ import annotations

from typing import Any

from stockgroup.account.models import SIDE_SELL, Holding
from stockgroup.traders.rules import effective_stop_line

# 条件监控的固定触发规则文案（契约 §2.1 逐字固定，全角冒号，不许改写）
TRIGGER_RULE: str = (
    "甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）"
)


def monitors_payload(
    holdings: list[Holding], conn: Any | None
) -> list[dict[str, Any]]:
    """把在手持仓装成 `monitors` 数组（每持仓一行 8 键）。

    功能：
        逐持仓取有效止损线与线名；三线全 0（`line_cents == 0`）的持仓不出行
        （该持仓不设线，不存在「监控什么」）。`conn` 为 None 时吊灯线按 0 处理
        （`traders/rules.chandelier_line_cents` 已兜底），不中断装配。
        顺序与入参 `holdings` 一致（`load_holdings` 按代码升序，保持稳定）。

    参数：
        holdings: 该账户在手持仓列表。
        conn: 只读数据库连接；None 表示取不到吊灯线。

    返回：
        监控项列表，每项 8 键：`code` / `name` / `side`（恒为「卖出」）/
        `line_cents` / `line_type` / `five_line_cents` / `qty` / `trigger_rule`。
        无持仓或三线全 0 时返回空列表 `[]`，不造占位行。

    异常：
        `ValueError`: 某持仓含费成本价非正（`hard_stop_line_cents` 的既有校验）。

    副作用：只读数据库（每个产出的持仓查一次 `ratchet` 表）。
    """
    rows: list[dict[str, Any]] = []
    for holding in holdings:
        # 有效止损线与线名共用同一处取价（不在本函数复算第二套 max）
        line_cents, line_type = effective_stop_line(holding, conn)
        if line_cents <= 0:
            continue
        rows.append(
            {
                "code": holding.code,
                "name": holding.name,
                "side": SIDE_SELL,
                "line_cents": line_cents,
                "line_type": line_type,
                "five_line_cents": holding.hard_stop_line_cents(),
                "qty": holding.qty,
                "trigger_rule": TRIGGER_RULE,
            }
        )
    return rows
