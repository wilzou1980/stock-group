"""手续费与印花税的唯一计算层。

功能：
    买入与卖出的费用口径只在这里实现一次（`spec.md` SC-010「一份逻辑一个实现」）：
    买入 `手续费 = 成交额 × 0.0003`、印花税 `= 0`；
    卖出 `手续费 = 成交额 × 0.0003`、印花税 `= 成交额 × 0.0005`。
    费率一律取 `config.FEE_RATE` / `config.TAX_RATE`，本模块不写死任何数字。

参数：无。
返回：无。
异常：方向不是 `买入` / `卖出` 时抛 `ValueError`。
副作用：无（纯计算，不读写数据库）。

依据：`trader-contracts.md` §2.1、`spec.md` FR-052~FR-056。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from stockgroup import config
from stockgroup.account.models import SIDE_BUY, SIDE_SELL

# 金额保留两位小数的刻度：费用一律 quantize 到这个刻度，禁内置 round()
_CENT_STEP: Decimal = Decimal("0.01")

# 金额为零时的返回值，避免下游拿 None 做乘法
_ZERO: Decimal = Decimal("0.00")


def compute_fees(side: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    """按买卖方向算手续费与印花税。

    功能：
        买入只收手续费，卖出既收手续费又收印花税。
        方法不读任何实例状态，可安全地以未绑定方式调用。

    参数：
        side: `买入` 或 `卖出`，严格字面比对，不做大小写归一、不做前缀匹配。
        amount: 成交金额（元）。允许 0，负数视为非法入参。

    返回：
        (手续费, 印花税) 元，均为两位小数的 `Decimal`。

    异常：
        ValueError: 方向不是 `买入` / `卖出`，或金额为负时抛出。

    副作用：无（纯计算）。
    """
    # 方向必须严格命中两个中文字面之一，任何别的写法都算调用方传错
    if side not in (SIDE_BUY, SIDE_SELL):
        raise ValueError(
            f"买卖方向只能是「{SIDE_BUY}」或「{SIDE_SELL}」，收到 {side!r}"
        )
    if amount < 0:
        raise ValueError(f"成交金额不能为负，收到 {amount}")
    if amount == 0:
        return _ZERO, _ZERO
    # 手续费双边都收：万三
    fee = (amount * config.FEE_RATE).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)
    # 印花税只在卖出时收：万五；买入恒为 0
    tax = _ZERO
    if side == SIDE_SELL:
        tax = (amount * config.TAX_RATE).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)
    return fee, tax


def buy_cost_total(amount: Decimal) -> Decimal:
    """算买入的含费总成本。

    功能：含费总成本 = 成交额 + 手续费 + 印花税（买入税为 0）。
        该值是 `holding.cost_total_cents` 与「含费成本价」的唯一来源。

    参数：
        amount: 成交额（元）。

    返回：含费总成本（元，两位小数）。

    异常：
        ValueError: 方向校验不适用；金额为负时由 `compute_fees` 抛出。

    副作用：无（纯计算）。
    """
    fee, tax = compute_fees(SIDE_BUY, amount)
    return (amount + fee + tax).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)


def sell_net_proceeds(amount: Decimal) -> Decimal:
    """算卖出的净得金额。

    功能：净得 = 成交额 − 手续费 − 印花税。
        该值是资金等式④「现金 = 本金 − Σ买入支出 + Σ卖出净得」里的卖出项。

    参数：
        amount: 成交额（元）。

    返回：净得（元，两位小数）。

    异常：
        ValueError: 金额为负时由 `compute_fees` 抛出。

    副作用：无（纯计算）。
    """
    fee, tax = compute_fees(SIDE_SELL, amount)
    return (amount - fee - tax).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)
