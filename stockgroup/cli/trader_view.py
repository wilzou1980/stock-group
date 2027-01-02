"""`trader` 子命令的渲染层：把复盘载荷渲染成 JSON 子结构与中文文本。

功能：
    从 `cli/trader_run.py` 拆出来，只为守住 `plan.md` Q-23 的「Python 单文件
    ≤ 600 行」上限（`coding-standard-compliance.md:123`，开发经理 2026-12-05 裁定）。
    本模块**不做任何业务判定**：只把调用方算好的字典排成 JSON 子结构与文本行，
    一个算术都不重算——数字的唯一来源是 `trader_run._build_payload`。

    固定四项顺序（资产总额 / 收益情况 / 持仓情况 / 次日交易计划）是
    `spec.md` FR-121 的硬要求，顺序不许换；四项之后另起三节打印
    当日成交、离场判定、选股候选，供验收看「到底跑出了什么」。

参数：
    各函数收 `payload` 字典或其中的一段，字段名见 `_build_payload` 的返回结构。

返回：字典、字典列表或文本行列表。

异常：无（只读入参，不做校验）。

副作用：无（不读库、不读文件、不打印）。

依据：`contracts/cli-contracts.md` 命令 6 与 D.4 字段类型约定、`spec.md` FR-121/FR-145。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from stockgroup.account import ledger
from stockgroup.account.models import Holding


def yuan(cents: int) -> str:
    """把整数分渲染成两位小数的元文本。

    功能：
        文本输出给人看用元，内部与 JSON 一律整数分（`cli-contracts.md` D.4）；
        换算只经 `account/ledger.py:cents_to_yuan`，不在这里另写一套除法。

    参数：
        cents: 金额（分）。

    返回：形如 `205173.27` 的字符串。

    异常：无。

    副作用：无。
    """
    return str(ledger.cents_to_yuan(int(cents)))


def percent_text(value: Decimal) -> str:
    """把百分点数值渲染成固定 4 位小数文本。

    功能：文本里统一 4 位小数，避免 `2.5866` 与 `2.59` 混排造成误读。

    参数：
        value: 百分点数值。

    返回：形如 `2.5866` 的字符串。

    异常：无。

    副作用：无。
    """
    return f"{value:.4f}"


def holdings_payload(
    prices: dict[str, int | None], holdings: list[Holding]
) -> list[dict[str, Any]]:
    """把持仓渲染成 JSON 数组。

    功能：
        每项给代码、名称、股数、含费成本价、止损价、当日收盘价与市值。
        收盘价取不到时 `last_cents` 与 `market_value_cents` 都为 `null`
        （`cli-contracts.md` D.4：缺失用 null，不许用 0 占位——0 是真实价格）。

        价格由调用方先算好传进来（`代码 -> 分或 None`），本函数不碰数据端口：
        渲染层一旦自己去查行情，就会出现「渲染时才取价」的隐式副作用，
        同一份载荷打两次可能得到两个市值。

    返回：字典列表，顺序与 `holdings` 一致。

    异常：无。

    副作用：无。
    """
    result: list[dict[str, Any]] = []
    for holding in holdings:
        last = prices.get(holding.code)
        result.append(
            {
                "code": holding.code,
                "name": holding.name,
                "qty": holding.qty,
                "cost_px_cents": holding.cost_px_cents,
                "stop_price_cents": holding.stop_price_cents,
                "buy_date": holding.buy_date,
                "last_cents": last,
                "market_value_cents": None if last is None else holding.qty * last,
            }
        )
    return result


def trades_payload(rows: list[dict[str, Any]], as_of_text: str) -> list[dict[str, Any]]:
    """挑出当日成交并渲染成 JSON 数组。

    功能：
        只列 `trade_date == as_of` 的成交（复盘四段里的「当日成交」）；
        历史成交不列——它们的汇总已经体现在现金与持仓里。

    参数：
        rows: `trader_run._load_trade_rows` 的返回值。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：字典列表，按主键升序。

    异常：无。

    副作用：无。
    """
    result: list[dict[str, Any]] = []
    for row in rows:
        if str(row["trade_date"]) != as_of_text:
            continue
        result.append(
            {
                "code": str(row["code"]),
                "name": str(row["name"]),
                "side": str(row["side"]),
                "qty": int(row["qty"]),
                "price_cents": int(row["price_raw_cents"]),
                "fee_cents": int(row["fee_cents"]),
                "tax_cents": int(row["tax_cents"]),
                "op_type": str(row["op_type"]),
                "reason": str(row["reason"]),
                "close_reason": str(row.get("close_reason") or ""),
            }
        )
    return result


def orders_payload(decisions: list[Any]) -> list[dict[str, Any]]:
    """把离场判定渲染成「次日挂单计划」JSON 数组。

    功能：
        每条给代码、方向、执行价（甲类三条结构线触发时为 None，按次日开盘价成交）、
        是否顺延、理由与清仓原因；另带 `qty`（0 = 全卖，正数 = 部分卖出股数，
        W233 新增键，不破坏既有 9 键）。本批只出计划不落库。

    参数：
        decisions: `apply_stops` 返回的 `ExitDecision` 列表。

    返回：字典列表。

    异常：无。

    副作用：无。
    """
    return [
        {
            "code": item.code,
            "side": "卖出",
            "source": item.source,
            "op_type": item.op_type,
            "price_cents": item.price_cents,
            "exec_date": item.exec_date,
            "deferred": bool(item.deferred),
            "reason": item.reason,
            "close_reason": item.close_reason,
            "qty": int(getattr(item, "qty", 0)),
        }
        for item in decisions
    ]


def candidates_payload(items: list[Any]) -> list[dict[str, Any]]:
    """把候选股渲染成 JSON 数组。

    功能：
        只给代码、名称、档位、理由与结构价——本批不下单，所以不算股数、不算金额
        （那要现金与实际成交价，属流水线的下一阶段）。另给 `structure_line_cents`
        字段，值逐字镜像同对象的 `structure_cents`（需求 2027-01-02 选股页 A 类清单
        结构线价）：不新增计算、不改 `structure_cents` 语义，仅把该价透出给前端
        作「结构线价」列。

    参数：
        items: `Candidate` 列表。

    返回：字典列表，每项含 code/name/tier/reason/structure_cents/structure_line_cents。

    异常：无。

    副作用：无。
    """
    return [
        {
            "code": item.code,
            "name": item.name,
            "tier": item.tier,
            "reason": item.reason,
            "structure_cents": item.structure_cents,
            # 逐字镜像同对象 structure_cents，供选股页 A 档清单展示「结构线价」
            "structure_line_cents": item.structure_cents,
        }
        for item in items
    ]


def render_text(payload: dict[str, Any]) -> list[str]:
    """把载荷渲染成复盘四段的中文文本。

    功能：
        固定四项顺序（资产总额 / 收益情况 / 持仓情况 / 次日交易计划），
        顺序不许换（`spec.md` FR-121 硬要求）；随后另起三节打印
        当日成交、离场判定与选股候选。

    参数：
        payload: `trader_run._build_payload` 的返回值。

    返回：待逐行打印的文本行列表。

    异常：无。

    副作用：无。
    """
    lines: list[str] = [
        f"=== {payload['trader']}（{payload['trader_id']}）复盘 {payload['as_of']} ===",
        (
            f"- 资产总额：{yuan(payload['total_asset_cents'])} 元"
            f"（现金 {yuan(payload['cash_cents'])} 元，"
            f"持仓市值 {yuan(payload['market_value_cents'])} 元）"
        ),
        (
            f"- 收益情况：累计 {yuan(payload['profit_cum_cents'])} 元"
            f"（{percent_text(Decimal(str(payload['profit_cum_pct'])))}%），"
            f"当日 {yuan(payload['profit_day_cents'])} 元"
            f"（{percent_text(Decimal(str(payload['profit_day_pct'])))}%）"
        ),
    ]
    lines.append(_holdings_line(payload["holdings"]))
    lines.append(_orders_line(payload["orders"]))
    lines.append("")
    lines.append(f"[当日成交] {len(payload['trades'])} 笔")
    for row in payload["trades"]:
        lines.append(
            f"  {row['code']} {row['name']} {row['side']} {row['qty']} 股"
            f" @ {yuan(row['price_cents'])} 元（{row['op_type']}，{row['reason']}）"
        )
    lines.append(f"[离场判定] {len(payload['orders'])} 条")
    for row in payload["orders"]:
        price = (
            "次日开盘"
            if row["price_cents"] is None
            else f"{yuan(row['price_cents'])} 元"
        )
        lines.append(
            f"  {row['code']} {row['source']} → {price}"
            f"（{'顺延' if row['deferred'] else '当日'}，"
            f"清仓原因 {row['close_reason'] or '未定'}）"
        )
    lines.append(f"[选股候选] {payload['candidate_count']} 只")
    note = str(payload.get("leftlong_gate_note") or "")
    if note:
        lines.append(note)
    for row in payload["candidates"]:
        tier = f"[{row['tier']}]" if row["tier"] else ""
        lines.append(f"  {row['code']} {row['name']} {tier} {row['reason']}")
    return lines


def _holdings_line(holdings: list[dict[str, Any]]) -> str:
    """渲染「持仓情况」那一行。

    功能：
        无持仓写「无持仓」；有持仓则逐只列代码、名称、股数、含费成本价与市值，
        用中文分号连接（简报第二节的既有排版）。

    参数：
        holdings: `holdings_payload` 的返回值。

    返回：一行文本。

    异常：无。

    副作用：无。
    """
    if not holdings:
        return "- 持仓情况：无持仓"
    items = [
        f"{row['code']} {row['name']} {row['qty']} 股"
        f"（成本 {yuan(row['cost_px_cents'])} 元，"
        f"市值 {yuan(row['market_value_cents'] or 0)} 元）"
        for row in holdings
    ]
    return "- 持仓情况：" + "；".join(items)


def _orders_line(orders: list[dict[str, Any]]) -> str:
    """渲染「次日交易计划」那一行。

    功能：
        无离场挂单写「无离场挂单」；有则逐条列代码、方向、触发来源与理由。

    参数：
        orders: `orders_payload` 的返回值。

    返回：一行文本。

    异常：无。

    副作用：无。
    """
    if not orders:
        return "- 次日交易计划：无离场挂单"
    items = [
        f"{row['code']} {row['side']}（{row['source']}，{row['reason']}）"
        for row in orders
    ]
    return "- 次日交易计划：" + "；".join(items)


# 本模块对外导出的名字
__all__ = [
    "candidates_payload",
    "holdings_payload",
    "orders_payload",
    "percent_text",
    "render_text",
    "trades_payload",
    "yuan",
]
