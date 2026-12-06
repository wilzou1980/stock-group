"""仓位上限计算层。

功能：
    单只开仓金额上限的唯一实现处（`spec.md` SC-010「一份逻辑一个实现」）。
    上限 = 当时总资产 ÷ 3，是**金额上限，不是现金门槛**：
    现金 9,265.27 元少于上限 68,391.09 元时，仍允许用现金以内金额开仓
    （用户 2026-10-24 拍板，见 `trader-contracts.md` §2.2）。

参数：无。
返回：无。
异常：总资产非正时抛 `ValueError`。
副作用：无（纯计算，不读写数据库）。

依据：`trader-contracts.md` §2.2、`spec.md` FR-047/FR-048。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from stockgroup import config

# 金额保留两位小数的刻度：上限一律 quantize 到这个刻度，禁内置 round()
_CENT_STEP: Decimal = Decimal("0.01")


def position_limit(total_asset: Decimal) -> Decimal:
    """算单只开仓金额上限。

    功能：
        上限 = 总资产 ÷ `config.POSITION_SIZE_DIVISOR`（= 3）。
        下限不参与运算：本函数只把"上限"算出来，是否真的买、买多少由调用方结合现金决定。
        **不要在这里对现金做 min()**——那会把"金额上限"错误地变成"现金门槛"，
        导致现金少时直接放弃开仓而不是按现金内金额开仓。

    参数：
        total_asset: 当时总资产（元）。允许整数 `Decimal(600000)` 与两位小数两种形态。

    返回：
        开仓金额上限（元，两位小数）。

    异常：
        ValueError: 总资产小于等于 0 时抛出。

    副作用：无（纯计算）。
    """
    if total_asset <= 0:
        raise ValueError(f"总资产必须为正才能算仓位上限，收到 {total_asset}")
    limit = (total_asset / config.POSITION_SIZE_DIVISOR).quantize(
        _CENT_STEP, rounding=ROUND_HALF_UP
    )
    return limit


def affordable_qty(price_cents: int, budget_cents: int, lot_size: int = 100) -> int:
    """按预算与股价算可买股数（取整到整手）。

    功能：
        买入股数必须是一手（100 股）的整数倍；钱不够一手返回 0。
        本函数只管股数，不含任何手续费判断——费用在 `account/fees.py` 里算一次。

    参数：
        price_cents: 计划成交价（分/股），必须为正。
        budget_cents: 可用于本笔的金额（分），通常是「仓位上限」与「可用现金」的较小值。
        lot_size: 每手股数，缺省 100。

    返回：可买股数（股），不足一手返回 0。

    异常：
        ValueError: 股价或每手股数非正时抛出。

    副作用：无（纯计算）。
    """
    if price_cents <= 0:
        raise ValueError(f"成交价必须为正，收到 {price_cents} 分")
    if lot_size <= 0:
        raise ValueError(f"每手股数必须为正，收到 {lot_size}")
    if budget_cents <= 0:
        return 0
    # 一手成本：价格 × 每手股数；整除法求手数，避免浮点误差累积
    one_lot_cents = price_cents * lot_size
    lots = budget_cents // one_lot_cents
    return int(lots) * lot_size
