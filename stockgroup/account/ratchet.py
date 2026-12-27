"""棘轮（吊灯止损线）的峰值维护规则。

功能：
    吊灯线 = 买入后最高收盘价 − ATR 倍数 × ATR14，且**只上不下**：
    峰值创新高才更新，任何情况下不许往下调。本模块只提供判定与 SQL 片段，
    真正的写库由 `data/store.py` 在同一事务里执行。

参数：无。
返回：无。
异常：峰值非正时抛 `ValueError`。
副作用：无（不建连接、不写库）。

依据：`data-model.md` §2.4（ratchet 表）、`trader-contracts.md` §2.5。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from stockgroup import config

# 价格与金额保留两位小数的刻度
_PRICE_STEP: Decimal = Decimal("0.01")

# 只上不下判定的容差（1e-9）：避免因分位换算的四舍五入把"持平"误判成"新高"
PEAK_EPSILON: Decimal = Decimal("1e-9")

# 唯一合法的棘轮更新 SQL：带 peak_close_cents < :peak_cents 条件即天然只上不下，
# 少了这个条件就会把峰值往下改，吊灯线随之失真
RATCHET_UPDATE_SQL: str = (
    "UPDATE ratchet SET peak_close_cents = :peak_cents, peak_date = :peak_date,"
    " chandelier_cents = :chandelier_cents, updated_at = :updated_at"
    " WHERE code = :code AND account_id = :account_id AND peak_close_cents < :peak_cents"
)


def is_new_peak(new_close_cents: int, peak_close_cents: int) -> bool:
    """判断新收盘价是否构成峰值新高。

    功能：
        棘轮"只上不下"的第一道门：新收盘价严格大于旧峰值（含 1e-9 容差）才算新高。
        持平不算新高，避免每天无谓地重写一行。

    参数：
        new_close_cents: 今日收盘价（分）。
        peak_close_cents: 已记录的峰值收盘价（分）。

    返回：True 表示应更新峰值，False 表示保持原值。

    异常：无（负数按"不是新高"处理，不猜）。

    副作用：无（纯计算）。
    """
    if new_close_cents <= 0 or peak_close_cents < 0:
        return False
    gap = Decimal(new_close_cents) - Decimal(peak_close_cents)
    return gap > PEAK_EPSILON


def chandelier_cents(peak_close_cents: int, atr_cents: int) -> int:
    """按峰值收盘价与 ATR 算吊灯线。

    功能：
        吊灯线 = 峰值收盘价 − `config.CHANDELIER_ATR_MULTIPLE`（= 3）× ATR14。
        结果按 0.01 元刻度 `ROUND_HALF_UP` 舍入，禁内置 round()。

    参数：
        peak_close_cents: 峰值收盘价（分）。
        atr_cents: ATR14（分）。

    返回：吊灯线价格（分）；若算出非正值则返回 0（视为不设吊灯线）。

    异常：
        ValueError: 峰值非正时抛出（峰值非正说明数据已坏）。

    副作用：无（纯计算）。
    """
    if peak_close_cents <= 0:
        raise ValueError(f"峰值收盘价必须为正，收到 {peak_close_cents} 分")
    line = (
        Decimal(peak_close_cents) - Decimal(atr_cents) * config.CHANDELIER_ATR_MULTIPLE
    )
    rounded = line.quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    if rounded <= 0:
        return 0
    return int(rounded)


def effective_stop_cents(
    stop_price_cents: int,
    neckline_cents: int,
    chandelier_cents_value: int,
    cost_px_cents: int,
) -> int:
    """算甲/乙判定用的有效止损线。

    功能：
        有效止损线 = max(止损价, 颈线, 吊灯线)，但**吊灯线只在高于含费成本价时才参与**：
        买入初期吊灯线常低于成本价，此时它不构成止损依据（`trader-contracts.md` §2.5）。

    参数：
        stop_price_cents: 买入时按 close − 2×ATR14 定的止损价（分）。
        neckline_cents: 形态颈线价（分），无形态传 0。
        chandelier_cents_value: 吊灯线（分），未生成传 0。
        cost_px_cents: 含费成本价（分）。

    返回：有效止损线（分）；四条线全为 0 时返回 0（表示不设结构止损）。

    异常：无（全 0 输入不算错，按"不设线"处理）。

    副作用：无（纯计算）。
    """
    candidates = [max(0, stop_price_cents), max(0, neckline_cents)]
    # 吊灯线只在高于含费成本价时才算作止损依据
    if chandelier_cents_value > 0 and chandelier_cents_value > cost_px_cents:
        candidates.append(chandelier_cents_value)
    return max(candidates)
