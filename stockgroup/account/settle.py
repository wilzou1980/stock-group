"""记账落库：把当日已定价的卖出决策写进四表与 `account.cash_cents`。

功能：
    `trader <trader_id> <date> --commit` 的写库实现。本单（W189）只落**卖出**：
    `trade`（成交流水）+ `holding`（持仓物化）+ `ratchet`（棘轮）+ `stopcount`
    （三线计数）+ `account.cash_cents`（现金快照），一次调用 = 一个 `BEGIN IMMEDIATE`。

    四道上层不许越的线（契约 `ledger-write-contracts.md` §一）：
    ① 不重算决策：成交计划一律由 `TraderBase.sell()`（`traders/base.py:484`）产出，
       费率、净得、股数都取自它，本模块只负责落盘；
    ② 不 import `csv`、不写文件、不碰行情表（`bar`）；
    ③ 金额一律整数分，`Decimal` 只出现在取整的那一行；
    ④ 失败整笔回滚，不吞异常、不许「部分成功继续」。

    落库判据只有一条（契约 §2.2）：`price_cents is not None and deferred is False`。
    写成显式 if（`is_settleable`），不用 `try/except IntegrityError` 兜——
    `trade.price_raw_cents` 是 NOT NULL，把 `orders` 整体当成交写必撞约束。

参数：无（模块级只有函数与常量）。

返回：无。

异常：
    `GateFailure`: 决策对应的持仓行不存在、卖出股数超过持仓、或账户行不存在
        ——都是「数据在但不对」，由 `cli.main()` 翻成退出码 2。

    **现金重放结果为负时不抛**：新建库常常只拷部分历史（种子库就是这样——
    `leftlong` 快照现金 81175 分，但 `trade` 只从 2026-11-10 起，重放必然为负），
    若把负现金判成失败，真实成交会被全部挡住。`account.cash_cents` 允许为负，
    它是「`trade` 流水不完整」的信号，不是写入失败；`_sync_cash` 按原值回写。

副作用：
    写入 `trade` / `holding` / `ratchet` / `stopcount` 四表并回写
    `account.cash_cents`；全部在调用方传入连接的一个写事务内完成。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md`
      §二（触发条件）、§三（逐列映射）、§四（事务）、§五（幂等）、§七（现金同步）；
      `data-model.md` §2.3~§2.6（四表 DDL）。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup.account import ledger
from stockgroup.account.models import SIDE_BUY, SIDE_SELL
from stockgroup.data import db
from stockgroup.errors import GateFailure

# 取整刻度：成本价与成本扣减都是「分」，取整到整数分
_CENT_STEP: Decimal = Decimal(1)


def is_settleable(order: dict[str, Any]) -> bool:
    """判断一条离场决策能否当次落库（契约 §2.2 的唯一判据）。

    功能：
        只有「有成交价」且「未顺延到次日」的决策才算当次成交。
        甲类三条结构线（止损价 / 颈线 / 吊灯）的 `price_cents` 为 `None`、
        `deferred` 为 `True`，语义是「次日开盘价成交」，价未知，一律不落库。

    参数：
        order: `cli/trader_view.orders_payload` 产出的单条挂单计划字典。

    返回：能落库返回 `True`，否则 `False`。

    异常：无。

    副作用：无（纯判断）。
    """
    # 判据必须写成显式 if：缺价或顺延的决策不得进入写入路径
    if order.get("price_cents") is None:
        return False
    return order.get("deferred") is False


def settle_sells(
    conn: Any,
    account: Any,
    holdings: list[Any],
    orders: list[dict[str, Any]],
    trader: Any,
    as_of: Any,
    as_of_text: str,
    now_utc: str,
) -> list[dict[str, Any]]:
    """把当日已定价的卖出决策落进五处持久状态。

    功能：
        ① 按判据过滤 `orders`；② 逐条用 `trader.sell()` 造成交计划（不自己算费率）；
        ③ 在一个 `BEGIN IMMEDIATE` 里按「trade → holding → ratchet → stopcount →
        account」顺序写入；④ 每笔先按七元组判重，命中即跳过不写。

    参数：
        conn: 已打开的连接（`db.connect` 已置 `PRAGMA foreign_keys = ON`）。
        account: `account.models.Account`，提供账户标识、本金与账户行校验。
        holdings: 在手持仓（`trader_run.load_holdings` 的返回）。
        orders: `build_payload` 的 `orders` 段（次日挂单计划）。
        trader: 该账户对应的策略实例，只为调 `sell()` 取费率与净得。
        as_of: 交易日（`date`），传给 `sell()` 做 T+1 判定。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        now_utc: `created_at` / `updated_at` 取值（UTC TEXT），由调用方统一取一次时钟。

    返回：
        落库回执行列表，每项含 `table` / `action`（`insert` / `skip` / `delete` /
        `update`）/ `key`（人读的一行）与 `line`（打印用的一行）。

    异常：
        `GateFailure`: 持仓行缺失、卖出股数超过持仓或账户行缺失。

        **现金重放为负不抛**：该情形由 `_sync_cash` 按重放值原样回写，属
        「`trade` 流水不完整」的信号，见模块 docstring 同一段的说明。

    副作用：写四表并回写现金；事务提交或整体回滚。
    """
    # ledger=legacy 时在构造计划之前拒绝，保证四表与现金零写入
    ledger.require_ledger_writable()
    account_id = str(account.account_id)
    plans, skips = _build_plans(
        conn, account_id, holdings, orders, trader, as_of, as_of_text
    )
    results: list[dict[str, Any]] = list(skips)
    if not plans:
        # 全部决策都是「此前已落库」的重跑：只回 skip 回执，一行都不写
        return results

    with db.transaction(conn):
        for order, plan in plans:
            if _trade_exists(conn, account_id, plan):
                results.append(_skip_result(account_id, plan))
                continue
            _insert_trade(conn, account_id, plan, order.get("close_reason"), now_utc)
            results.append(_insert_result(account_id, plan))
            cleared = _shrink_holding(conn, account_id, plan, now_utc, results)
            # 只有清仓才删棘轮与三线计数：还有余股时这两张表的行依然有效，
            # 删掉会让「持仓存在但防线记录消失」，第二天棘轮从零重算（等价于把棘轮废掉）
            if cleared:
                results.append(_drop_line(conn, "ratchet", account_id, plan["code"]))
                results.append(_drop_line(conn, "stopcount", account_id, plan["code"]))
        _sync_cash(conn, account, as_of_text, now_utc)
    return results


def _build_plans(
    conn: Any,
    account_id: str,
    holdings: list[Any],
    orders: list[dict[str, Any]],
    trader: Any,
    as_of: Any,
    as_of_text: str,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]]]:
    """把挂单计划翻成成交计划，并把「此前已落库」的决策折成 skip 回执。

    功能：
        只对 `is_settleable` 为真的决策造计划；费率与净得一律调 `trader.sell()`，
        本模块不重复实现 `amount × 0.0003` 这类算式（契约 §一）。

        持仓行缺失有两种成因，必须分开处理：
        ① 上一次 `--commit` 已把它清仓并落过成交 → 这是**重跑**，按契约 §5.2 跳过；
        ② 帐里根本没有这只票 → 数据不一致，`GateFailure` fail closed。
        判据是「同户同票同日同向同价同类型的成交行是否存在」，存在即①。

    参数：
        conn: 已打开的连接（只读，用于①的判重查询）。
        account_id: 账户标识。
        holdings: 在手持仓。
        orders: 次日挂单计划。
        trader: 策略实例。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：`(成交计划列表, 跳过回执列表)`；两个列表同时为空表示无可落库决策。

    异常：
        `GateFailure`: 决策指向的代码既不在 `holdings` 里、也无历史成交行。
        `GateFailure`: 同价同量的历史成交行有多条，无法判定是否重跑。
        `GateFailure`: T+1 未到或股数为 0，`sell()` 返回 `None`（判定与落库打架）。

    副作用：无（只调纯计算的 `sell()` 与只读查询）。
    """
    index = {str(item.code): item for item in holdings}
    plans: list[tuple[dict[str, Any], dict[str, Any]]] = []
    skips: list[dict[str, Any]] = []
    for order in orders:
        if not is_settleable(order):
            # 未定价（甲类三线）或顺延到次日：留在「次日挂单计划」，不写任何表
            continue
        plan, skip = _plan_one(
            conn, account_id, index, order, trader, as_of, as_of_text
        )
        if plan is not None:
            plans.append((order, plan))
        elif skip is not None:
            skips.append(skip)
        else:  # pragma: no cover - `_plan_one` 的约定保证二者必居其一
            raise GateFailure(f"{order['code']} 的卖出决策既无计划也无跳过回执")
    return plans, skips


def _plan_one(
    conn: Any,
    account_id: str,
    index: dict[str, Any],
    order: dict[str, Any],
    trader: Any,
    as_of: Any,
    as_of_text: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """把一条已定价决策翻成「待写入计划」或「跳过回执」，二者必居其一。

    功能：
        持仓行仍在 → 调 `trader.sell()` 出成交计划（费率与净得由它算）；
        持仓行不在 → 查当日是否已落过这一笔：落过即重跑，出 skip 回执；
        既没有持仓也没有历史成交 → 数据不一致，`GateFailure`。

    参数：
        conn: 已打开的连接（只读）。
        account_id: 账户标识。
        index: 持仓字典（代码 → 持仓）。
        order: 单条挂单计划。
        trader: 策略实例。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：`(成交计划, None)` 或 `(None, 跳过回执)`；两者不得同时为 `None`。

    异常：
        `GateFailure`: 既无持仓也无当日成交行；或历史成交行命中多条。
        `GateFailure`: `sell()` 返回 `None`（T+1 未到或股数为 0）。

    副作用：无（只调纯计算的 `sell()` 与只读查询）。
    """
    code = str(order["code"])
    holding = index.get(code)
    if holding is None:
        settled = _settled_plan(conn, account_id, order, as_of_text)
        if settled is None:
            raise GateFailure(
                f"{code} 有计划落库的卖出决策，但持仓表里没有这只票、"
                "也无当日成交行，账与判定不一致"
            )
        return None, _skip_result(account_id, settled)
    plan = trader.sell(
        holding,
        as_of,
        int(order["price_cents"]),
        str(order["op_type"]),
        str(order["reason"]),
        qty=int(order.get("qty", 0) or 0),
    )
    if plan is None:
        raise GateFailure(
            f"{code} 的卖出决策标了当次成交，但 sell() 判定不可卖（T+1 未到或股数为 0）"
        )
    return plan, None


def _settled_plan(
    conn: Any, account_id: str, order: dict[str, Any], as_of_text: str
) -> dict[str, Any] | None:
    """查这条决策此前是否已落过库，落了就拼出一份「跳过用」的计划。

    功能：
        重跑 `--commit` 时持仓行已被上次清掉，`trader.sell()` 无从计算股数；
        此时以库里的成交行为准，取它的 `qty` 拼出判重文案所需的最小计划。
        判重维度取七元组去掉 `qty` 的六项——`qty` 正是要回填的未知量。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        order: 单条挂单计划。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：命中则返回含 `code` / `trade_date` / `qty` / `price_cents` 的字典；
        未命中返回 `None`。

    异常：
        `GateFailure`: 同维度命中多行，无法判定是重跑还是分笔成交（契约 §5.4）。

    副作用：只读一次数据库。
    """
    rows = conn.execute(
        "SELECT qty FROM trade WHERE account_id = ? AND code = ? AND trade_date = ?"
        " AND side = ? AND price_raw_cents = ? AND op_type = ? ORDER BY id",
        (
            account_id,
            str(order["code"]),
            as_of_text,
            SIDE_SELL,
            int(order["price_cents"]),
            str(order["op_type"]),
        ),
    ).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        raise GateFailure(
            f"{order['code']} 在 {as_of_text} 有 {len(rows)} 笔同价同类型卖出成交，"
            "无法判定本次是重跑还是真实分笔，拒绝落库（契约 §5.4）"
        )
    return {
        "code": str(order["code"]),
        "trade_date": as_of_text,
        "qty": int(rows[0]["qty"]),
        "price_cents": int(order["price_cents"]),
    }


def _trade_exists(conn: Any, account_id: str, plan: dict[str, Any]) -> bool:
    """按七元组判断该笔成交是否已在库里（契约 §5.1 的判重键）。

    功能：
        判重键 = `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)`。
        必须含 `qty` 与 `price_raw_cents`：seed 里同户同票同日同向存在多笔真实成交，
        少了这两列会把两笔并成一笔。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        plan: `sell()` 产出的成交计划。

    返回：已存在返回 `True`。

    异常：无。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT 1 FROM trade WHERE account_id = ? AND code = ? AND trade_date = ?"
        " AND side = ? AND qty = ? AND price_raw_cents = ? AND op_type = ? LIMIT 1",
        (
            account_id,
            str(plan["code"]),
            str(plan["trade_date"]),
            SIDE_SELL,
            int(plan["qty"]),
            int(plan["price_cents"]),
            str(plan["op_type"]),
        ),
    ).fetchone()
    return row is not None


def _insert_trade(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    close_reason: str | None,
    now_utc: str,
) -> None:
    """写一行成交流水（卖出形态，契约 §3.1）。

    功能：
        `cost_total_cents` 卖出必须留 `NULL`；`net_proceeds_cents` 取 `sell()`
        算好的净得；`name` 取 `sell()` 带回的持仓简称（`ExitDecision` 没有名称字段）。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        plan: 成交计划。
        close_reason: 清仓原因，可为 `None`（真正止盈时留空）。
        now_utc: 行时间戳。

    返回：无。

    异常：
        `sqlite3.IntegrityError`: 列约束或外键被违反时由 SQLite 抛出，
        本函数不吞，交由 `db.transaction` 回滚。

    副作用：向 `trade` 插一行。
    """
    conn.execute(
        "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
        " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
        " op_type, reason, created_at, updated_at, close_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            account_id,
            str(plan["code"]),
            str(plan["name"]),
            SIDE_SELL,
            int(plan["qty"]),
            int(plan["price_cents"]),
            None,
            int(plan["net_proceeds_cents"]),
            int(plan["fee_cents"]),
            int(plan["tax_cents"]),
            str(plan["trade_date"]),
            str(plan["op_type"]),
            str(plan["reason"]),
            now_utc,
            now_utc,
            close_reason,
        ),
    )


def _shrink_holding(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    now_utc: str,
    results: list[dict[str, Any]],
) -> bool:
    """按卖出股数扣减持仓，清仓则删行（契约 §3.2）。

    功能：
        全仓卖出（本单唯一形态，`ExitDecision` 不带股数）删掉持仓行；
        部分卖出按「扣减 = ROUND_HALF_UP(成本价 × 卖出股数)」扣成本，
        再按「剩余成本 / 剩余股数」重算含费成本价，两者都走 `ROUND_HALF_UP`。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        plan: 成交计划（用 `code` 与 `qty`）。
        now_utc: 行时间戳。
        results: 落库回执列表，本函数把回执项追加进去。

    返回：本次卖出是否把该持仓清空（`True` 表示已删行，`ratchet`/`stopcount` 也该删）。

    异常：
        `GateFailure`: 持仓行不存在，或卖出股数超过持仓 / 非正。

    副作用：删除或更新一行 `holding`；向 `results` 追加一条回执。
    """
    row = conn.execute(
        "SELECT qty, cost_total_cents, cost_px_cents FROM holding"
        " WHERE code = ? AND account_id = ?",
        (str(plan["code"]), account_id),
    ).fetchone()
    if row is None:
        raise GateFailure(
            f"holding 表里没有 {account_id} 的 {plan['code']}，卖出无处扣减"
        )
    old_qty = int(row["qty"])
    sell_qty = int(plan["qty"])
    if sell_qty <= 0 or sell_qty > old_qty:
        raise GateFailure(
            f"{plan['code']} 卖出 {sell_qty} 股超过持仓 {old_qty} 股，拒绝落库"
        )
    if sell_qty == old_qty:
        conn.execute(
            "DELETE FROM holding WHERE code = ? AND account_id = ?",
            (str(plan["code"]), account_id),
        )
        results.append(
            _line_result("holding", "delete", account_id, plan, "清仓，删除持仓行")
        )
        return True
    _partial_holding(conn, account_id, plan, row, sell_qty, now_utc, results)
    return False


def _partial_holding(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    row: Any,
    sell_qty: int,
    now_utc: str,
    results: list[dict[str, Any]],
) -> None:
    """部分卖出：按比例扣成本并重算含费成本价（契约 §3.2）。

    功能：
        `扣减 = ROUND_HALF_UP(成本价 × 卖出股数)`，
        剩余成本价 = `ROUND_HALF_UP(剩余成本总额 / 剩余股数)`；
        两步都走 `ROUND_HALF_UP`（禁用内置 `round()`，它是银行家舍入）。

        **部分卖出接线（W233）**：`ExitDecision` 已加 `qty` 字段（`traders/types.py`），
        `trader_view.orders_payload` 输出 `qty` 键，`_plan_one` 已把它传给
        `trader.sell(..., qty=...)`；`qty=0` 沿用 `SELL_ALL`（全仓），正数走减仓分支。
        当前生产上只有左长 8.4 减半会产出正数 `qty`（`holding.qty // 2`）。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        plan: 成交计划（用 `code`）。
        row: 已读出的持仓行（`qty` / `cost_total_cents` / `cost_px_cents`）。
        sell_qty: 本次卖出股数（已校验为正且小于持仓）。
        now_utc: 行时间戳。
        results: 落库回执列表。

    返回：无。

    异常：无（入参已由调用方校验）。

    副作用：更新一行 `holding`；向 `results` 追加一条回执。
    """
    deduct = int(
        (Decimal(int(row["cost_px_cents"])) * Decimal(sell_qty)).quantize(
            _CENT_STEP, rounding=ROUND_HALF_UP
        )
    )
    remain_qty = int(row["qty"]) - sell_qty
    remain_total = int(row["cost_total_cents"]) - deduct
    cost_px = int(
        (Decimal(remain_total) / Decimal(remain_qty)).quantize(
            _CENT_STEP, rounding=ROUND_HALF_UP
        )
    )
    conn.execute(
        "UPDATE holding SET qty = ?, cost_total_cents = ?, cost_px_cents = ?,"
        " updated_at = ? WHERE code = ? AND account_id = ?",
        (remain_qty, remain_total, cost_px, now_utc, str(plan["code"]), account_id),
    )
    results.append(
        _line_result("holding", "update", account_id, plan, f"减仓，余 {remain_qty} 股")
    )


def _drop_line(conn: Any, table: str, account_id: str, code: str) -> dict[str, Any]:
    """清仓后删掉该票的棘轮行 / 三线计数行。

    功能：
        `ratchet` 与 `stopcount` 都以「持仓存在」为前提：持仓没了，这两张表
        的行就是孤儿。契约 §3.3 明写清仓要 DELETE 棘轮行；`stopcount` 契约只写了
        「每持仓固定三行」，未明写清仓处置，本实现按同一口径删行，
        已在 W189 回执的「契约问题」一节登记请开发经理确认。

    参数：
        conn: 已打开的连接。
        table: 表名，只接受 `ratchet` 或 `stopcount`（由本模块常量传入）。
        account_id: 账户标识。
        code: 6 位股票代码。

    返回：回执项。

    异常：无（删不到行不报错，说明本来就没有）。

    副作用：删除 `table` 的匹配行。
    """
    # 表名只允许这两个：SQL 拼接不接受外部输入，避免注入面
    if table not in ("ratchet", "stopcount"):
        raise GateFailure(f"不支持清空该表：{table}")
    conn.execute(
        f"DELETE FROM {table} WHERE code = ? AND account_id = ?", (code, account_id)
    )
    return {
        "table": table,
        "action": "delete",
        "key": f"{account_id} {code}",
        "line": f"deleted  {table:<10}  {account_id} {code} 清仓行已删除",
    }


def _sync_cash(conn: Any, account: Any, as_of_text: str, now_utc: str) -> None:
    """按流水重算并回写 `account.cash_cents`（契约 §七）。

    功能：
        现金必须由 `ledger.cash_after_trades(本金, 买入支出, 卖出净得)` 重放得出，
        **不用**「旧值 ± 本笔」增量算——历史一旦有缺口，增量法会把错累积下去。
        `account.cash_cents` 仍是派生量，权威源是 `trade` 流水，写它只为让
        UI 与交易员读到同一个现金数。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account: 账户（用 `account_id` 与 `principal_cents`）。
        as_of_text: 结算截止日 `'YYYY-MM-DD'`（含当日）。
        now_utc: 行时间戳。

    返回：无。

    异常：
        `GateFailure`: 账户行不存在。

        **重放结果为负不是异常**：`ledger.cash_after_trades` 只在「本金为负」或
        「某笔买入金额为负」时抛 `ValueError`，算出的现金本身为负它照常返回。
        此时本函数按该负值原样回写 `account.cash_cents`，不抛——负现金是
        「`trade` 流水不完整」的信号（初建库只拷部分历史时必然出现），
        调用方 / UI 据此判断流水完整性，不要把它当写入失败。

    副作用：更新一行 `account`。
    """
    rows = conn.execute(
        "SELECT side, cost_total_cents, net_proceeds_cents FROM trade"
        " WHERE account_id = ? AND trade_date <= ? ORDER BY trade_date, id",
        (str(account.account_id), as_of_text),
    ).fetchall()
    buys = [
        int(row["cost_total_cents"])
        for row in rows
        if str(row["side"]) == SIDE_BUY and row["cost_total_cents"] is not None
    ]
    sells = [
        int(row["net_proceeds_cents"])
        for row in rows
        if str(row["side"]) == SIDE_SELL and row["net_proceeds_cents"] is not None
    ]
    try:
        cash_cents = ledger.cash_after_trades(int(account.principal_cents), buys, sells)
    except ValueError as err:
        # 只有「本金为负」或「某笔买入支出为负」才走到这里（`cash_after_trades` 不做
        # 非负值检查）；那是调用方传错了方向，属「数据在但不对」，翻成门禁失败。
        # 重放结果本身为负不会进来——那种情况下方照原值回写，不抛。
        raise GateFailure(
            f"{account.account_id} 按流水重放的入参不合法：{err}"
        ) from err
    cursor = conn.execute(
        "UPDATE account SET cash_cents = ?, updated_at = ? WHERE id = ?",
        (int(cash_cents), now_utc, str(account.account_id)),
    )
    if cursor.rowcount != 1:
        raise GateFailure(f"account 表里没有账户 {account.account_id}，现金无处回写")


def _insert_result(account_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    """构造「成交行已写入」的落库回执项。

    功能：统一回执文案，供文本模式打印与 JSON 的 `committed` 数组共用。

    参数：
        account_id: 账户标识。
        plan: 成交计划。

    返回：回执项。

    异常：无。副作用：无。
    """
    key = _plan_key(account_id, plan)
    return {
        "table": "trade",
        "action": "insert",
        "key": key,
        "line": f"inserted  trade  {key} 已写入",
    }


def _skip_result(account_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    """构造「重复成交已跳过」的落库回执项（契约 §5.3 文案）。

    功能：重跑同一计划时打印一行 `skipped`，不拒绝、不产生第二行、不静默。

    参数：
        account_id: 账户标识。
        plan: 成交计划。

    返回：回执项。

    异常：无。副作用：无。
    """
    key = _plan_key(account_id, plan)
    return {
        "table": "trade",
        "action": "skip",
        "key": key,
        "line": f"skipped  trade  {key} 已存在，未重复写入",
    }


def _line_result(
    table: str, action: str, account_id: str, plan: dict[str, Any], note: str
) -> dict[str, Any]:
    """构造 holding 变更的落库回执项。

    功能：把表名、动作、人读说明拼成统一结构，避免三处各写一套文案。

    参数：
        table: 表名。
        action: 动作。
        account_id: 账户标识。
        plan: 成交计划。
        note: 说明文字。

    返回：回执项。

    异常：无。副作用：无。
    """
    key = f"{account_id} {plan['code']}"
    return {
        "table": table,
        "action": action,
        "key": key,
        "line": f"{action:<9}{table:<10}  {key} {note}",
    }


def _plan_key(account_id: str, plan: dict[str, Any]) -> str:
    """把一笔成交计划拼成人读的判重键文本。

    功能：与契约 §5.3 的输出格式一致（账户、代码、日期、方向、股数、价格）。

    参数：
        account_id: 账户标识。
        plan: 成交计划。

    返回：形如 `rightlong 600036 2026-12-04 卖出 1500 股 @4218` 的一段文本。

    异常：无。副作用：无。
    """
    return (
        f"{account_id} {plan['code']} {plan['trade_date']}"
        f" {SIDE_SELL} {int(plan['qty'])} 股 @{int(plan['price_cents'])}"
    )


__all__ = ["is_settleable", "settle_sells"]
