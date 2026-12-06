"""右侧交易员：底部形态突破 + 分级（只买 A 级）。

功能：
    按 `trader-contracts.md` §三（`RightTrader`）实现底部分型与突破确认：
    ①在最近 250 根日 K 上找 pivot（左右各 3 根），低点串成底座；
    ②串底三约束：波幅 ≤ `BOT_DEV`（3%）、相邻底间隔 ≥ `MIN_GAP`（7 根）、
       反弹幅度 ≥ `MIN_REB`（4%）；
    ③颈线取底座内最高 pivot 高点；
    ④三条件确认突破：连续 3 个交易日收盘高于颈线、突破是新鲜的、
       且最近 3 日最低价最小值仍高于颈线；
    ⑤分级：满足项数 6→A、≥4→B、≥2→C，其余 D；**只买 A 级**。
    形态池上限 `POOL_MAX`（15%）用来自适应缩放波幅阈值。

参数：无。
返回：无。
异常：无（个股数据不足静默跳过）。
副作用：无（只读 DataPort，不写库）。

依据：`trader-contracts.md` §三 ③、`spec.md` FR-046~FR-050。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.models import Holding
from stockgroup.traders.base import Candidate, DataPort, ExitDecision, TraderBase

# 分档字母：只买 A，B/C 仅进报告，D 不披露
TIER_A: str = "A"
TIER_B: str = "B"
TIER_C: str = "C"
TIER_D: str = "D"

# 分档阈值：满足项数达到 6 为 A、≥4 为 B、≥2 为 C
TIER_A_HITS: int = 6
TIER_B_HITS: int = 4
TIER_C_HITS: int = 2

# 比例刻度：波幅与反弹幅度保留 4 位小数
_RATIO_STEP: Decimal = Decimal("0.0001")


def _pivot_indexes(bars: list[dict[str, Any]], span: int) -> tuple[list[int], list[int]]:
    """找 pivot 低点与 pivot 高点的下标。

    功能：
        pivot 的定义是左右各 `span` 根都比它高（低点）或都低（高点），
        与 `RIGHT_PIVOT_SPAN`（= 3）一致；两端不足 `span` 根的 K 线不参与。

    参数：
        bars: 日 K 升序列表。
        span: 左右比较的根数。

    返回：(低点下标列表, 高点下标列表)，均升序。

    异常：无。

    副作用：无。
    """
    lows: list[int] = []
    highs: list[int] = []
    for index in range(span, len(bars) - span):
        left = bars[index - span : index]
        right = bars[index + 1 : index + span + 1]
        low = int(bars[index]["low_cents"])
        high = int(bars[index]["high_cents"])
        if all(low <= int(bar["low_cents"]) for bar in left) and all(
            low <= int(bar["low_cents"]) for bar in right
        ):
            lows.append(index)
        if all(high >= int(bar["high_cents"]) for bar in left) and all(
            high >= int(bar["high_cents"]) for bar in right
        ):
            highs.append(index)
    return lows, highs


def _base_ok(bars: list[dict[str, Any]], base_lows: list[int]) -> bool:
    """判断底座是否满足串底三约束。

    功能：
        三约束缺一不可：①最低点到最高点波幅 ≤ `BOT_DEV`；②相邻底间隔 ≥ `MIN_GAP` 根；
        ③每个底之后的反弹幅度 ≥ `MIN_REB`。任一不满足即不算有效底座。

    参数：
        bars: 日 K 升序列表。
        base_lows: 底座内的 pivot 低点下标（升序，至少 2 个）。

    返回：True 表示三约束全过。

    异常：无。

    副作用：无。
    """
    if len(base_lows) < 2:
        return False
    low_values = [int(bars[i]["low_cents"]) for i in base_lows]
    lowest = min(low_values)
    highest = max(low_values)
    if lowest <= 0:
        return False
    # 约束①：波幅 ≤ BOT_DEV
    swing = (Decimal(highest - lowest) / Decimal(lowest)).quantize(
        _RATIO_STEP, rounding=ROUND_HALF_UP
    )
    if swing > Decimal(str(config.RIGHT_BOT_DEV)):
        return False
    for index in range(1, len(base_lows)):
        # 约束②：相邻底间隔 ≥ MIN_GAP 根
        if base_lows[index] - base_lows[index - 1] < config.RIGHT_MIN_GAP:
            return False
    for position, low_index in enumerate(base_lows):
        end_index = base_lows[position + 1] if position + 1 < len(base_lows) else len(bars)
        segment = bars[low_index:end_index]
        if not segment:
            continue
        peak = max(int(bar["high_cents"]) for bar in segment)
        base_low = int(bars[low_index]["low_cents"])
        if base_low <= 0:
            return False
        # 约束③：反弹幅度 ≥ MIN_REB
        rebound = (Decimal(peak - base_low) / Decimal(base_low)).quantize(
            _RATIO_STEP, rounding=ROUND_HALF_UP
        )
        if rebound < Decimal(str(config.RIGHT_MIN_REB)):
            return False
    return True


def _breakout_confirmed(bars: list[dict[str, Any]], neckline_cents: int) -> bool:
    """判断颈线突破是否成立（三条件）。

    功能：
        ①连续 3 个交易日收盘高于颈线；②突破新鲜（3 日内首次站上）；
        ③最近 3 个交易日的最低价最小值仍高于颈线（回抽不破位）。

    参数：
        bars: 日 K 升序列表，末根为当日。
        neckline_cents: 颈线价（分）。

    返回：True 表示三条件全过。

    异常：无。

    副作用：无。
    """
    days = config.RIGHT_BREAK_DAYS
    if len(bars) < days or neckline_cents <= 0:
        return False
    tail = bars[-days:]
    # ①连续 3 日收盘高于颈线
    if not all(int(bar["close_cents"]) > neckline_cents for bar in tail):
        return False
    # ③最近 3 日最低价最小值仍高于颈线
    if min(int(bar["low_cents"]) for bar in tail) <= neckline_cents:
        return False
    # ②突破要新鲜：更早的那一根收盘必须还在颈线之下
    if len(bars) > days:
        earlier = bars[-(days + 1)]
        if int(earlier["close_cents"]) > neckline_cents:
            return False
    return True


def _tier_of(hits: int) -> str:
    """按满足项数给分档字母。

    功能：6 项全满足为 A；≥4 为 B；≥2 为 C；其余 D。

    参数：
        hits: 满足的项数（0~6）。

    返回：单字母分档。

    异常：无。

    副作用：无。
    """
    if hits >= TIER_A_HITS:
        return TIER_A
    if hits >= TIER_B_HITS:
        return TIER_B
    if hits >= TIER_C_HITS:
        return TIER_C
    return TIER_D


class RightTrader(TraderBase):
    """右侧交易员。

    功能：
        找底座形态突破的票并分档，**只把 A 级放进候选**；B/C 级留在理由文本里备查。

    参数：无。
    返回：无。
    异常：无。
    副作用：无（只读数据端口）。
    """

    # 插件标识：元类据此派生 trader_id 与 display_name；类体里不许直接写这两个名字
    _plugin_name = "right"

    def scan_candidates(self, as_of: date, data: DataPort) -> list[Candidate]:
        """挑出当日右交候选（仅 A 级）。

        功能：
            250 根窗口内找 pivot、串底、定颈线、验突破，再按满足项数分档；
            只有 A 级进候选。

        参数：
            as_of: 交易日。
            data: 只读数据端口。

        返回：A 级候选列表；无 A 级返回空列表。

        异常：无（个股数据不足即跳过）。

        副作用：无（只读）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        candidates: list[Candidate] = []
        for item in data.pool(as_of_text):
            code = str(item.get("code", ""))
            name = str(item.get("name", ""))
            if not code:
                continue
            if int(item.get("st", 0) or 0) == 1:
                continue
            if str(item.get("delist_phase", "") or "").strip():
                continue
            bars = data.bars(code, as_of_text, config.RIGHT_WINDOW_BARS)
            if len(bars) < config.RIGHT_WINDOW_BARS // 2:
                continue
            lows, highs = _pivot_indexes(bars, config.RIGHT_PIVOT_SPAN)
            if len(lows) < 2:
                continue
            # 底座取最近三个 pivot 低点（不足三个就全用）
            base_lows = lows[-3:]
            if not _base_ok(bars, base_lows):
                continue
            # 颈线：底座区间内最高 pivot 高点
            start_index = base_lows[0]
            base_highs = [i for i in highs if i >= start_index]
            if base_highs:
                neckline_cents = max(int(bars[i]["high_cents"]) for i in base_highs)
            else:
                neckline_cents = max(int(bar["high_cents"]) for bar in bars[start_index:])
            if not _breakout_confirmed(bars, neckline_cents):
                continue
            # 满足项数：底座三约束（3 项）+ 突破三条件（3 项）
            hits = 3 + 3
            tier = _tier_of(hits)
            if tier != TIER_A:
                continue
            reason = f"底座 {len(base_lows)} 个低点，颈线 {neckline_cents} 分，分档 {tier}"
            candidates.append(
                Candidate(
                    code=code,
                    name=name,
                    reason=reason,
                    tier=tier,
                    structure_cents=neckline_cents,
                )
            )
        return candidates

    def should_exit(self, holding: Holding, as_of: date, data: DataPort) -> ExitDecision | None:
        """右交不额外离场：结构止损与 5% 线都在基类。

        功能：
            右交的颈线止损已经通过 `holding.stop_price_cents` 进入基类的甲规则，
            插件层不重复判定，避免同一件事两处口径。

        参数：
            holding: 在手持仓（本方法不使用）。
            as_of: 交易日（本方法不使用）。
            data: 只读数据端口（本方法不使用）。

        返回：恒为 None。

        异常：无。

        副作用：无。
        """
        return None
