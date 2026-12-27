"""买入判定：首仓三条硬约束与左长加仓的统一入口。

功能：
    `TraderBase.buy` 的实际实现在这里，而不是写在 `base.py` 里。两条理由：

    1. **单文件 600 行上限**（Q-23，开发经理 2026-12-05 定）。`traders/base.py`
       原有 580 行，加仓判定与首仓共用同一套「仓位上限 + 现金 + 整手取整」逻辑，
       写进 base 必然超限。
    2. **首仓与加仓必须共用同一处除法与取整**。首仓是「总资产 1/3 与现金取小」后
       按整手买；加仓是「预算 1/3、剩余预算、剩余总额、现金」四者取小后按整手买。
       两段若各写一遍 `//` 与费率换算，迟早有一边漂移；这里统一走
       `position_limit`（唯一实现）与 `affordable_qty`（唯一实现）。

    已持仓时按账户类型分流：右长 / 右交**一律返回 None**（契约 §2.7① 硬禁止，无例外）；
    左长交给 `addposition.check_add_position` 判 §2.7② 五条件与两条禁止项。

参数：无。
返回：`plan_buy` 返回成交计划字典或 None。
异常：无（所有不可买路径都返回 None，不抛）。
副作用：加仓路径只读数据库（三次 SELECT），不写任何表。

依据：`specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.0（buy 签名）、
     §2.2（单只开仓金额上限）、§2.7（加仓五条件与成本重算）、
     `docs/决策/拍板记录_20261207_Q27_Q33.md` §三。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.models import SIDE_BUY, Holding
from stockgroup.account.position import affordable_qty, position_limit
from stockgroup.traders import addposition
from stockgroup.traders.types import LOT_SIZE

# 分与元的换算：库内金额一律整数分，费率计算接口按元收付
_CENTS_PER_YUAN: int = 100


def plan_buy(
    trader: Any,
    candidate: Any,
    as_of: date,
    price_cents: int,
    cash_cents: int,
    total_asset_cents: int,
    held_codes: list[str],
    holding: Holding | None = None,
    bars: list[dict[str, Any]] | None = None,
    valuation: dict[str, Any] | None = None,
    indicators: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """首仓与加仓的统一买入判定入口（`TraderBase.buy` 的实际实现）。

    功能：
        首仓（未持有该代码）走原来的三条硬约束：①单只金额 ≤ 总资产/3；
        ②同账户同持 ≤ 3 只；③资金不足按可买股数取整到一手。任一条不满足返回 None。

        已持仓（`candidate.code in held_codes`）时：
        - 右长 / 右交 → **直接返回 None**（契约 §2.7① 硬禁止，无例外）；
        - 左长 → 交给 `check_add_position` 判五条件与两条禁止项，
          全过才返回合并后的成交计划，否则返回 None。

        「没有传 `holding` 却被要求加仓」一律返回 None（fail-closed）——
        拿不到持仓股数与含费成本就无法做 §2.7③ 的成本重算，硬算等于编数。

    参数：
        trader: 交易员实例（提供 `trader_id`、`conn` 与 `compute_fees`）。
        candidate: 候选股。
        as_of: 交易日。
        price_cents: 计划成交价（分/股）。
        cash_cents: 可用现金（分）。
        total_asset_cents: 当时总资产（分）。
        held_codes: 当前已持仓代码列表。
        holding: 该代码的在手持仓；加仓时必传，首仓不传。
        bars: 截至当日的日 K（加仓判条件①与 MA60 乖离用）。
        valuation: 估值分位字典（加仓判条件①用）。
        indicators: 财务指标字典（加仓判条件①的四道基本面门槛用）。

    返回：
        成交计划字典（含 qty/cost_total_cents/fee_cents；加仓时另含
        `is_add_position`、`qty_new`、`cost_total_new_cents`、`cost_px_new_cents`）；
        不可买返回 None。

    异常：无（加仓路径的所有失败都转成 None）。

    副作用：加仓路径只读数据库（三次 SELECT），不写任何表。
    """
    if len(held_codes) >= config.MAX_HOLDINGS_PER_ACCOUNT:
        return None
    # 已持仓：按账户类型分流，只有左长可能放行
    if candidate.code in held_codes:
        if holding is None or bars is None:
            return None
        decision = addposition.check_add_position(
            trader_id=str(trader.trader_id),
            holding=holding,
            as_of=as_of,
            price_cents=price_cents,
            cash_cents=cash_cents,
            total_asset_cents=total_asset_cents,
            bars=bars,
            valuation=valuation,
            indicators=indicators,
            conn=getattr(trader, "conn", None),
        )
        if not decision.allowed:
            return None
        return {
            "code": candidate.code,
            "name": candidate.name,
            "qty": decision.qty,
            "price_cents": decision.price_cents,
            "cost_total_cents": decision.cost_total_cents,
            "fee_cents": decision.fee_cents,
            "tax_cents": 0,
            "trade_date": as_of.strftime(config.DATE_FORMAT_DASHED),
            # 加仓标记：落库时据此走「合并同一条 holding」而不是新开一行
            "is_add_position": True,
            "qty_new": decision.qty_new,
            "cost_total_new_cents": decision.cost_total_new_cents,
            "cost_px_new_cents": decision.cost_px_new_cents,
        }
    if price_cents <= 0 or cash_cents <= 0:
        return None
    # 仓位上限是金额上限：先把总资产分换算成元，再除以 3
    limit_yuan = position_limit(Decimal(total_asset_cents) / Decimal(_CENTS_PER_YUAN))
    limit_cents = int(
        (limit_yuan * Decimal(_CENTS_PER_YUAN)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )
    # 左长的首批只投预算的 40%（Q-35 拍板）：左长现状只走备选路径（纯左侧分批建仓），
    # 首批 40%、其后每批 ≤ 前批 80%（见 `addposition.per_batch_cap_cents`）。
    # 右长 / 右交**没有分批概念**（右交手册写「建仓为一次性全仓」），一行不许动，
    # 仍走 min(总资产 1/3, 现金) 一次到位——所以这里必须按 trader_id 分流，
    # 不许把 40% 套到所有账户上（Q-35 决策文件 §三点五）。
    if str(trader.trader_id) == addposition.ADD_POSITION_ACCOUNT:
        limit_cents = addposition.first_batch_budget_cents(limit_cents)
    budget_cents = min(limit_cents, cash_cents)
    qty = affordable_qty(price_cents, budget_cents, LOT_SIZE)
    if qty <= 0:
        return None
    amount = Decimal(price_cents) * Decimal(qty) / Decimal(_CENTS_PER_YUAN)
    fee, tax = trader.compute_fees(SIDE_BUY, amount)
    fee_cents = int(
        (fee * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    tax_cents = int(
        (tax * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    return {
        "code": candidate.code,
        "name": candidate.name,
        "qty": qty,
        "price_cents": price_cents,
        "cost_total_cents": price_cents * qty + fee_cents + tax_cents,
        "fee_cents": fee_cents,
        "tax_cents": tax_cents,
        "trade_date": as_of.strftime(config.DATE_FORMAT_DASHED),
    }


__all__ = ["plan_buy"]
