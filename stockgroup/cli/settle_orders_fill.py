"""`settle-orders` 判定与落库段：A/B 两类判成交、成交落库（契约 §2.4.7.4~§2.4.7.8）。

功能：
    从 `cli/settle_orders.py` 拆出来的判定与落库实现，使单文件不超过 600 行
    （`docs/规范/代码编写规范_20261204.md` 的建议值）：
    ①`judge_orders` 逐条判 A 类（按执行日 `open_cents`）与 B 类（买看
    `low_cents <= 挂单价`、卖看 `high_cents >= 挂单价`、成交价恒为挂单价），
    停牌（末根 `trade_date` 不等于执行日）顺延；
    ②`commit_fills` 把当日成交落库：卖出走 `cli/trader_run.py:327 _commit_sells`
    （一个事务），买入走 `account/settle_buys.py:697 settle_buys`（逐笔独立事务），
    两份实现一行不改。

参数：见各函数。

返回：见各函数。

异常：
    `GateFailure`: 买单缺 `plan` 或 `plan` 缺键、`side` 非法、落库校验失败。

副作用：
    `commit_fills` 在 `--commit` 时写 `trade` / `holding` / `ratchet` /
    `stopcount` 与 `account.cash_cents`；其余函数只读行情。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md` §2.4.7（L386-611）。
"""

from __future__ import annotations

import copy
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup.account.fees import compute_fees
from stockgroup.account.models import SIDE_BUY, SIDE_SELL
from stockgroup.account.settle import is_settleable
from stockgroup.account.settle_buys import (
    buy_trade_exists,
    settle_buys,
    skip_receipt,
    validate_plan,
)
from stockgroup.cli import trader_run
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import GateFailure
from stockgroup.pipeline.progress import now_utc_text
from stockgroup.traders import get_trader_class


def judge_orders(
    port: HubDataPort, orders: list[dict[str, Any]], as_of_text: str
) -> dict[str, Any]:
    """逐条判定成交（A 类开盘价 / B 类触及），输出五档结果与待顺延单。

    功能：
        买单在判定前先校验 `plan` 子对象与必填键（与是否成交无关，缺即
        `GateFailure`，保证零写入）；每条挂单的结果分入 `filled` /
        `untouched` / `deferred` 之一，未成交与停牌的原样深拷贝进 `carry`。

    参数：
        port: 行情端口（只读 `bar`）。
        orders: 参与判定的挂单（新挂单 + 未被 superseded 的 carry）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。

    返回：
        字典，键为 `filled` / `untouched` / `deferred` / `carry` / `sells` /
        `buys`；`sells` 是已定价卖出单列表，`buys` 是 `(挂单, 执行日计划)` 列表。

    异常：
        `GateFailure`: 买单缺 `plan` 或 `plan` 缺键、`side` 不是买入/卖出。

    副作用：
        只读行情（SQLite 查询）。
    """
    filled: list[dict[str, Any]] = []
    untouched: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    carry: list[dict[str, Any]] = []
    sells: list[dict[str, Any]] = []
    buys: list[tuple[dict[str, Any], dict[str, Any]]] = []
    buy_index = 0
    for order in orders:
        plan: dict[str, Any] | None = None
        if str(order.get("side", "")) == SIDE_BUY:
            plan = _buy_plan(order)
            validate_plan(plan, buy_index)
            buy_index += 1
        kind, data = _judge_one(port, order, plan, as_of_text)
        if kind == "deferred":
            deferred.append(data)
            carry.append(copy.deepcopy(order))
        elif kind == "untouched":
            untouched.append(data)
            carry.append(copy.deepcopy(order))
        elif kind == "sell":
            sells.append(data["order"])
            filled.append(data["brief"])
        else:
            buys.append((data["order"], data["plan"]))
            filled.append(data["brief"])
    return {
        "filled": filled,
        "untouched": untouched,
        "deferred": deferred,
        "carry": carry,
        "sells": sells,
        "buys": buys,
    }


def _judge_one(
    port: HubDataPort,
    order: dict[str, Any],
    plan: dict[str, Any] | None,
    as_of_text: str,
) -> tuple[str, Any]:
    """判定单条挂单当日的结果：停牌顺延 / 未触及 / 成交（卖或买）。

    功能：
        停牌判定比末根 `trade_date` 是否等于执行日（`HubDataPort.bars` 在停牌日
        会返回更早的一根，不能拿空列表当停牌）；A 类绝不用 high/low 判、
        B 类绝不用 open 成交。

    参数：
        port: 行情端口。
        order: 单条挂单。
        plan: 买单已校验过的 `plan` 子对象；卖单为 None。
        as_of_text: 执行日 `'YYYY-MM-DD'`。

    返回：
        `(kind, data)`：`kind` ∈ `deferred` / `untouched` / `sell` / `buy`。

    异常：
        `GateFailure`: `side` 不是「买入」或「卖出」。

    副作用：
        只读行情。
    """
    code = str(order.get("code", ""))
    side = str(order.get("side", ""))
    if side not in (SIDE_BUY, SIDE_SELL):
        raise GateFailure(
            f"挂单 {code} 的 side={side!r} 不是「买入」或「卖出」，无法判定成交"
        )
    bars = port.bars(code, as_of_text, 1)
    if not bars or str(bars[-1]["trade_date"]) != as_of_text:
        return "deferred", _order_brief(order, None, "停牌顺延")
    bar = bars[-1]
    if not is_settleable(order):
        open_cents = int(bar["open_cents"])
        plan_price = open_cents if side == SIDE_BUY else None
        return _judge_filled(
            order, plan, code, side, open_cents, as_of_text, plan_price
        )
    price_cents = int(order["price_cents"])
    touched = (
        int(bar["low_cents"]) <= price_cents
        if side == SIDE_BUY
        else int(bar["high_cents"]) >= price_cents
    )
    if not touched:
        return "untouched", _order_brief(order, price_cents, "")
    return _judge_filled(order, plan, code, side, price_cents, as_of_text, None)


def _judge_filled(
    order: dict[str, Any],
    plan: dict[str, Any] | None,
    code: str,
    side: str,
    price_cents: int,
    as_of_text: str,
    plan_price_cents: int | None,
) -> tuple[str, dict[str, Any]]:
    """构造一笔当日成交的判定结果（卖出给出已定价单，买入给出执行日计划）。

    功能：
        卖出把 `price_cents` 置成交价、`deferred` 置 False，满足
        `settle_sells` 的 `is_settleable` 过滤（A 类必须先转成已定价单）；
        买入把 `plan["trade_date"]` 置执行日（A 类另把 `price_cents` 置开盘价），
        其余键原样，不重算 qty/fee。

    参数：
        order: 单条挂单。
        plan: 买单的 `plan` 子对象；卖单为 None。
        code: 股票代码。
        side: 方向「买入」或「卖出」。
        price_cents: 当日成交价（分/股）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        plan_price_cents: 买单需覆盖 `plan.price_cents` 时给开盘价，否则 None。

    返回：
        `("sell", {"order", "brief"})` 或 `("buy", {"order", "plan", "brief"})`。

    异常：
        `GateFailure`: 买单缺 `plan`（由 `_buy_plan` 抛出）。

    副作用：
        无（只拷贝字典）。
    """
    if side == SIDE_BUY:
        # A 类买单（挂单价为空、未顺延）执行日按开盘价成交，费用与含费成本必须按
        # 开盘价重算（裁定 Q-2）：旧值是按挂单日参考价算的，成交价一变就不能沿用
        is_open_market = (
            order.get("price_cents") is None and order.get("deferred") is False
        )
        day_plan = _plan_for_day(
            plan or _buy_plan(order),
            as_of_text,
            plan_price_cents,
            recompute_fee=is_open_market,
        )
        brief: dict[str, Any] = {
            "code": code,
            "side": SIDE_BUY,
            "price_cents": price_cents,
            "qty": int(day_plan.get("qty", 0) or 0),
        }
        return "buy", {"order": order, "plan": day_plan, "brief": brief}
    priced = dict(order)
    priced["price_cents"] = price_cents
    priced["deferred"] = False
    brief = {
        "code": code,
        "side": SIDE_SELL,
        "price_cents": price_cents,
        "qty": int(order.get("qty", 0) or 0),
    }
    return "sell", {"order": priced, "brief": brief}


def _buy_plan(order: dict[str, Any]) -> dict[str, Any]:
    """取买单挂单的 `plan` 子对象；缺失即门禁失败（契约 §2.4.7.5）。

    功能：
        B 类/A 类买单都必须带 `plan_buy` 原样形态的 `plan` 子对象；缺失时
        禁止执行层按账户预算现算 qty/费率，直接 `GateFailure` 退 2。

    参数：
        order: 单条挂单。

    返回：
        `plan` 子对象（原字典，未拷贝）。

    异常：
        `GateFailure`: `plan` 缺失或不是 JSON 对象。

    副作用：
        无。
    """
    code = str(order.get("code", ""))
    plan = order.get("plan")
    if not isinstance(plan, dict):
        raise GateFailure(
            f"{code} 的买入挂单缺 plan 子对象（契约 §2.4.7.5：买单挂单必须带 "
            "plan_buy 原样形态），拒绝执行"
        )
    return plan


def _plan_for_day(
    plan: dict[str, Any],
    as_of_text: str,
    price_cents: int | None,
    *,
    recompute_fee: bool = False,
) -> dict[str, Any]:
    """复制买入计划并把 `trade_date` 置执行日；A 类买单另把 `price_cents` 置开盘价并重算费用。

    功能：
        不修改原计划（carry 里仍保留原样）；B 类买单其余键原样，A 类买单只换
        `price_cents`，*并且当 `recompute_fee=True` 时* 按开盘价重算
        `fee_cents` / `tax_cents` / `cost_total_cents`（裁定 Q-2；费率唯一出处
        `account/fees.py::compute_fees`，不在本文件写 `× 0.0003`）。

    参数：
        plan: 买入计划。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        price_cents: A 类买单的成交价（开盘价）；B 类给 None 表示不改价。
        recompute_fee: 是否按成交价重算费用（仅 A 类买单为 True）。

    返回：
        执行日使用的计划副本。

    异常：
        无。

    副作用：
        无。
    """
    day_plan = copy.deepcopy(plan)
    day_plan["trade_date"] = as_of_text
    if price_cents is not None:
        day_plan["price_cents"] = price_cents
    if recompute_fee and price_cents is not None:
        qty = int(plan["qty"])
        # 金额（元）= 价（分）× 股数 ÷ 100；费用按元算、再乘 100 取整到分
        amount = Decimal(price_cents) * Decimal(qty) / Decimal(100)
        fee, tax = compute_fees(SIDE_BUY, amount)
        fee_cents = int(
            (fee * Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        tax_cents = int(
            (tax * Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        day_plan["fee_cents"] = fee_cents
        day_plan["tax_cents"] = tax_cents
        day_plan["cost_total_cents"] = price_cents * qty + fee_cents + tax_cents
    return day_plan


def _order_brief(
    order: dict[str, Any], price_cents: int | None, cause: str
) -> dict[str, Any]:
    """拼一条未触及 / 顺延明细（`code` / `side` / `price_cents`，顺延再带 cause）。

    功能：
        `--json` 的 `untouched` 与 `deferred` 数组元素；`price_cents` 给
        None 时取原挂单价（A 类可能是 None），`cause` 为空串时不写该键。

    参数：
        order: 单条挂单。
        price_cents: 成交价判定用价格；None 表示取挂单原价。
        cause: 顺延原因；空串表示未触及、不写该键。

    返回：
        明细字典。

    异常：
        无。

    副作用：
        无。
    """
    brief: dict[str, Any] = {
        "code": str(order.get("code", "")),
        "side": str(order.get("side", "")),
        "price_cents": order.get("price_cents") if price_cents is None else price_cents,
    }
    if cause:
        brief["cause"] = cause
    return brief


def commit_fills(
    conn: Any,
    port: HubDataPort,
    account: Any,
    trader_id: str,
    as_of: Any,
    as_of_text: str,
    verdict: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], int]:
    """`--commit` 的落库段：先卖后买（先回笼现金），返回实际成交/跳过/行/落库笔数。

    功能：
        分成卖出（`trader_run._commit_sells`，一个事务）与买入（`_commit_buys`，
        `settle_buys` 逐笔独立事务）两段；两份落库实现一行不改，回执由它们
        的返回值按 `table == "trade"` 分拣成 `filled` 与 `skipped`。

    参数：
        conn: 已打开的连接。
        port: 行情端口（买入取 `buy_quotes` 用）。
        account: 账户。
        trader_id: 账户标识。
        as_of: 执行日（`date`）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        verdict: `judge_orders` 的结果。

    返回：
        `(filled 明细列表, skipped 明细列表, 跳过回执行文本列表, 落库成交笔数)`。

    异常：
        `GateFailure`: 落库校验失败（持仓行缺失、`sell()` 判不可卖等）、买入计划
            缺键或 `trade_date` 不一致。
        `sqlite3.IntegrityError`: 约束冲突（由 SQLite 抛出，本函数不吞）。

    副作用：
        写 `trade` / `holding` / `ratchet` / `stopcount` 与 `account.cash_cents`。
    """
    filled: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    lines: list[str] = []
    inserted = 0
    sells = verdict["sells"]
    if sells:
        sell_filled, sell_skipped, sell_lines = _commit_sells_part(
            conn, account, sells, as_of, as_of_text
        )
        filled.extend(sell_filled)
        skipped.extend(sell_skipped)
        lines.extend(sell_lines)
        inserted += len(sell_filled)
    buys = verdict["buys"]
    if buys:
        buy_filled, buy_skipped, buy_lines, buy_inserted = _commit_buys(
            conn, port, account, trader_id, as_of_text, buys
        )
        filled.extend(buy_filled)
        skipped.extend(buy_skipped)
        lines.extend(buy_lines)
        inserted += buy_inserted
    return filled, skipped, lines, inserted


def _commit_sells_part(
    conn: Any,
    account: Any,
    sells: list[dict[str, Any]],
    as_of: Any,
    as_of_text: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """卖出落库：调 `trader_run._commit_sells`（一个事务），按回执分成交/跳过。

    功能：
        `settle_sells` 每条只回 `trade` 表的一行 `insert`/`skip` 与 holding 等
        的附带行；只把 `table == "trade"` 的行算作成交或跳过，避免把一条卖出
        数成多笔。

    参数：
        conn: 已打开的连接。
        account: 账户。
        sells: 已定价卖出单列表。
        as_of: 执行日（`date`）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。

    返回：
        `(filled 明细列表, skipped 明细列表, 跳过回执行文本列表)`。

    异常：
        `GateFailure`: 持仓行缺失、`sell()` 判不可卖、卖出股数超持仓。
        `sqlite3.IntegrityError`: 约束冲突（由 SQLite 抛出，本函数不吞）。

    副作用：
        写 `trade` / `holding` / `ratchet` / `stopcount` 与 `account.cash_cents`。
    """
    receipts = trader_run._commit_sells(conn, account, sells, as_of, as_of_text)
    filled: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    lines: list[str] = []
    for item in receipts:
        if item.get("table") != "trade":
            continue
        entry = _sell_entry_from_receipt(item)
        if item.get("action") == "skip":
            skipped.append(entry)
            lines.append(str(item["line"]))
        else:
            filled.append(entry)
    return filled, skipped, lines


def _commit_buys(
    conn: Any,
    port: HubDataPort,
    account: Any,
    trader_id: str,
    as_of_text: str,
    buys: list[tuple[dict[str, Any], dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], int]:
    """买入落库：调 `settle_buys`（逐笔独立事务），按落库前判重结果分成交/跳过。

    功能：
        `--commit` 才需要行情报价（`buy_quotes` 取收盘价与 ATR14）；判重沿用
        `settle_buys.buy_trade_exists`（七元组），落库前先记下每笔是否已存在，
        已存在进 `skipped` 并给一行 `skipped` 文本，否则进 `filled`。

    参数：
        conn: 已打开的连接。
        port: 行情端口。
        account: 账户（`display_name` 由交易员类取）。
        trader_id: 账户标识。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        buys: `(挂单, 执行日计划)` 列表。

    返回：
        `(filled 明细列表, skipped 明细列表, 跳过回执行文本列表, 落库笔数)`。

    异常：
        `GateFailure`: 计划缺键、`trade_date` 不一致、持仓行状态不符。
        `sqlite3.IntegrityError`: 约束冲突（由 SQLite 抛出，本函数不吞）。

    副作用：
        写四表与 `account.cash_cents`。
    """
    plans = [plan for _order, plan in buys]
    account_id = str(account.account_id)
    existed = [buy_trade_exists(conn, account_id, plan) for plan in plans]
    quotes = trader_run.buy_quotes(port, plans, as_of_text)
    display_name = str(get_trader_class(trader_id)().display_name)
    settle_buys(
        conn,
        account,
        plans,
        display_name,
        as_of_text,
        now_utc_text(),
        quotes,
        commit=True,
    )
    filled: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    lines: list[str] = []
    for index, plan in enumerate(plans):
        brief: dict[str, Any] = {
            "code": str(plan["code"]),
            "side": SIDE_BUY,
            "price_cents": int(plan["price_cents"]),
            "qty": int(plan["qty"]),
        }
        if existed[index]:
            skipped.append(brief)
            lines.append(str(skip_receipt(account_id, plan)["line"]))
        else:
            filled.append(brief)
    return filled, skipped, lines, len(filled)


def _sell_entry_from_receipt(item: dict[str, Any]) -> dict[str, Any]:
    """从卖出落库回执的 `key` 文本还原成交明细（code/side/price_cents/qty）。

    功能：
        `settle_sells` 的回执 `key` 固定形如
        `rightlong 600941 2026-12-04 卖出 600 股 @10379`（`account/settle.py:685`），
        按空格切出代码、股数与价格；解析不了按 0，只影响回执展示不参与账务。

    参数：
        item: 落库回执项（含 `key` / `action` / `line`）。

    返回：
        `{"code", "side", "price_cents", "qty"}`。

    异常：
        无。

    副作用：
        无。
    """
    parts = str(item.get("key", "")).split()
    code = parts[1] if len(parts) > 1 else ""
    qty = _int_or_zero(parts[4]) if len(parts) > 4 else 0
    tail = parts[-1] if parts else ""
    price = _int_or_zero(tail[1:]) if tail.startswith("@") else 0
    return {"code": code, "side": SIDE_SELL, "price_cents": price, "qty": qty}


def _int_or_zero(text: str) -> int:
    """把文本无损转成整数；转不了返回 0（只用于回执还原，不参与账务）。

    功能：
        回执 `key` 里的股数与价格是文本段，解析失败时给 0 让回执照常输出，
        不抛异常掩盖真实的落库结果。

    参数：
        text: 待转换的文本。

    返回：
        整数；`ValueError` 时返回 0。

    异常：
        无。

    副作用：
        无。
    """
    try:
        return int(text)
    except ValueError:
        return 0
