"""买入挂单生产者（`orders` 数组的买入侧，契约 `daily-write-gaps-contracts.md` §一）。

功能：
    `build_payload` 把「候选 → 能否买、买多少」收口在一个入口：逐只候选调
    `trader.buy(...)`（`traders/buy.py::plan_buy`），返回的成交计划原样放进
    order 的 `plan` 子对象（不另算 qty/费、不重算、不改一个键），再补上挂单层
    的字段（方向、来源、执行日、价格语义）。`trader.buy` 返回 None 的候选不挂单。

    A/B 类的区分不是独立字段，就是 `order["price_cents"]` 空不空（`settle.py:55`
    的 `is_settleable` 唯一判据）：`right`（右交）A 类 → `price_cents=None`、
    `deferred=False`、`plan.price_cents`=参考价（次日开盘市价买）；`rightlong` /
    `leftlong` B 类 → `price_cents`=参考价（触及才成交）。

参数：无（模块级只定义常量与纯函数）。

返回：无。

异常：无（`trader.buy` 返回 None 不算错；行情缺价跳过不编价）。

副作用：只读数据库与行情端口（`plan_buy` 加仓路径会读估值/指标/行情）。

依据：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md` §一（1.2~1.4）。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockgroup import config
from stockgroup.account.models import SIDE_BUY, Holding

# 各账户 `source` 取值（契约 §1.2：右交「右交-A」、右长「右长-候选」、左长按是否加仓分流）
_SOURCE_RIGHT: str = "右交-A"
_SOURCE_RIGHTLONG: str = "右长-候选"
_SOURCE_LEFTLONG_FIRST: str = "左长-首仓"
_SOURCE_LEFTLONG_ADD: str = "左长-加仓"


def _source_for(trader_id: str, plan: dict[str, Any]) -> str:
    """给出买入挂单的 `source` 文案。

    功能：
        按账户标识与计划是否加仓分流：`right` → 「右交-A」；`rightlong` →
        「右长-候选」；`leftlong` → 加仓「左长-加仓」、首仓「左长-首仓」。

    参数：
        trader_id: 账户标识（`right` / `rightlong` / `leftlong`）。
        plan: `plan_buy` 返回的计划（加仓带 `is_add_position=True`）。

    返回：`source` 字符串。

    异常：无。

    副作用：无。
    """
    if trader_id == "right":
        return _SOURCE_RIGHT
    if trader_id == "rightlong":
        return _SOURCE_RIGHTLONG
    # 剩余为 leftlong：加仓有计划里的 is_add_position 标记，首仓没有
    if bool(plan.get("is_add_position")):
        return _SOURCE_LEFTLONG_ADD
    return _SOURCE_LEFTLONG_FIRST


def build_buy_orders(
    trader: Any,
    candidates: list[Any],
    *,
    as_of: date,
    as_of_text: str,
    cash_cents: int,
    total_asset_cents: int,
    holdings: list[Holding],
    port: Any,
    next_date_text: str,
    conn: Any,
) -> list[dict[str, Any]]:
    """把候选列表装成买入挂单数组（每张挂单 12 键，含原样 `plan`）。

    功能：
        逐只候选：
        ① 参考价 = `trader_run.last_close_cents(port, code, as_of_text)`；
           取不到收盘价 → 该候选跳过（缺价不得编价）。
        ② `trader.buy(candidate, as_of, 参考价, cash_cents, total_asset_cents,
           held_codes, holding=..., bars=..., valuation=..., indicators=...)`
           ——返回 None → 该候选不挂单（不是错误）。
        ③ 挂单字典：`price_cents` 在 `right` 账户为 None（A 类开盘市价），
           其余账户为参考价（B 类触及成交）；`exec_date = next_date_text`
           （次日未入库时为 `""`，不编日期）；`qty = plan["qty"]`；
           `plan` 原样放入（不重算任何字段）。
        现金/总资产在每张挂单之间**不递减**（挂单是计划，成交由 `settle-orders`
        判定）。

    参数：
        trader: 策略实例（`TraderBase` 子类），提供 `.buy(...)` 与 `.trader_id`。
        candidates: `scan_candidates` 的返回（已按策略排序）。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        cash_cents: 当日可用现金（分）。
        total_asset_cents: 当日总资产（分）。
        holdings: 在手持仓（`load_holdings` 的返回）。
        port: 只读行情端口（取收盘价、日 K、估值、指标）。
        next_date_text: 次一交易日 `'YYYY-MM-DD'`；无次日行情时传 `""`。
        conn: 只读连接（加仓路径判条件用）。

    返回：
        挂单字典列表；无可买候选或全部被 `trader.buy` 拒绝时返回空列表 `[]`。

    异常：无（`trader.buy` 的失败路径均转成 None 返回）。

    副作用：只读数据库与行情端口（`plan_buy` 加仓路径的 SELECT）。
    """
    from stockgroup.cli.trader_run import last_close_cents

    held_codes = [holding.code for holding in holdings]
    # 已持仓按代码建索引：加仓路径要拿同名持仓行
    holding_by_code: dict[str, Holding] = {holding.code: holding for holding in holdings}
    trader_id = str(trader.trader_id)
    orders: list[dict[str, Any]] = []
    for candidate in candidates:
        price_cents = last_close_cents(port, candidate.code, as_of_text)
        if price_cents is None:
            continue
        plan = trader.buy(
            candidate,
            as_of,
            price_cents,
            cash_cents,
            total_asset_cents,
            held_codes,
            holding=holding_by_code.get(candidate.code),
            bars=port.bars(candidate.code, as_of_text, config.LEFTLONG_MIN_BARS),
            valuation=port.valuation(candidate.code, as_of_text),
            indicators=port.indicators(candidate.code, as_of_text),
        )
        if plan is None:
            continue
        # A 类（right）挂单价留空走次日开盘价；B 类挂单价 = 当日参考价
        order_price: int | None = None if trader_id == "right" else price_cents
        orders.append(
            {
                "code": candidate.code,
                "name": candidate.name,
                "side": SIDE_BUY,
                "source": _source_for(trader_id, plan),
                "op_type": SIDE_BUY,
                "price_cents": order_price,
                "exec_date": next_date_text,
                "deferred": False,
                "reason": str(candidate.reason),
                "close_reason": "",
                "qty": int(plan["qty"]),
                "plan": plan,
            }
        )
    return orders
