"""右侧长期持有交易员：突破 + 量能确认 + 不追高。

功能：
    按 `trader-contracts.md` §三（`RightLongTrader`）逐条实现五道门：
    ①剔除科创板/北交所/退市/ST；②日 K 不足 130 根剔除；③`dist = last/hi52 − 1`，
    `dist < −0.03` 剔除（即要求距 52 周高点不超过 3%）；④近 120~6 根里的最高价作
    `brk`，最近 3 根最高价全部 ≥ `brk` 才算有效突破；⑤量比 `volr` 降序排序。
    另按"收盘价高于 5 日均线 5 个百分点以上"标追高警示，但**不剔除**——只进理由文本
    供人工复核。本插件只实现 `scan_candidates` 与 `should_exit`，其余一律继承基类
    （`test_plugin_boundary.py` 按 `vars(cls)` 逐项检查，类体里所以不能带类型注解，
    否则会多出 `__annotations__` 成员被判越权）。

参数：无。
返回：无。
异常：无（数据缺失的个股静默跳过，不猜）。
副作用：无（只读 DataPort，不写库）。

依据：`trader-contracts.md` §三 ①、`spec.md` FR-020~FR-030。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.models import Holding
from stockgroup.traders.base import Candidate, DataPort, ExitDecision, TraderBase

# 需要剔除的代码前缀：688/689 科创板、8/4 北交所与新三板
EXCLUDED_PREFIXES: tuple[str, ...] = ("688", "689", "8", "4")

# ATR14 需要的根数：14 根真实波幅 + 1 根用于算第一根的昨收
ATR_BARS: int = config.ATR_WINDOW + 1

# 量比的分母根数：突破日往前 5 根均量
VOL_BASE_BARS: int = 5

# 价格刻度：两位小数，禁内置 round()
_PRICE_STEP: Decimal = Decimal("0.01")

# 距离刻度：右长距离判据保留 6 位小数，与契约的 −0.03 阈值比较
_DIST_STEP: Decimal = Decimal("0.000001")


def _is_excluded(code: str) -> bool:
    """判断代码是否落在需要剔除的板块前缀里。

    功能：科创板（688/689）与北交所/新三板（8/4）不进右长候选。

    参数：
        code: 6 位股票代码。

    返回：True 表示剔除。

    异常：无。

    副作用：无。
    """
    return code.startswith(EXCLUDED_PREFIXES)


def _atr14(bars: list[dict[str, Any]]) -> int:
    """按 Wilder 平滑算 ATR14（分）。

    功能：
        真实波幅 `TR = max(高−低, |高−昨收|, |低−昨收|)`；
        前 14 根取简单平均作种子，之后 `ATR = (ATR×13 + TR) / 14`（Wilder 平滑）。
        与"直接对 14 根取平均"不同，Wilder 是契约指定口径。

    参数：
        bars: 日 K 升序列表，含 high_cents/low_cents/close_cents。

    返回：ATR14（分，四舍五入到整数分）；根数不足返回 0。

    异常：无（根数不足按 0 处理，调用方据此剔除）。

    副作用：无。
    """
    if len(bars) < ATR_BARS:
        return 0
    trs: list[Decimal] = []
    for index in range(1, len(bars)):
        high = Decimal(int(bars[index]["high_cents"]))
        low = Decimal(int(bars[index]["low_cents"]))
        prev_close = Decimal(int(bars[index - 1]["close_cents"]))
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    if len(trs) < config.ATR_WINDOW:
        return 0
    # 种子：前 14 根真实波幅的简单平均
    atr = sum(trs[: config.ATR_WINDOW]) / Decimal(config.ATR_WINDOW)
    # Wilder 平滑：后续每根按 (ATR×13 + TR) / 14 递推
    for tr in trs[config.ATR_WINDOW :]:
        atr = (atr * Decimal(config.ATR_WINDOW - 1) + tr) / Decimal(config.ATR_WINDOW)
    return int(atr.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _distance_to_high_pct(last_cents: int, hi_cents: int) -> Decimal:
    """算距 52 周高点的相对距离。

    功能：`dist = last / hi52 − 1`，负数表示低于高点；契约要求 `dist >= −0.03`。

    参数：
        last_cents: 最新收盘价（分）。
        hi_cents: 52 周最高价（分）。

    返回：相对距离（小数，保留 6 位）。

    异常：
        ValueError: 52 周最高价非正时抛出（无高点无法算距离）。

    副作用：无。
    """
    if hi_cents <= 0:
        raise ValueError(f"52 周最高价必须为正，收到 {hi_cents} 分")
    return (Decimal(last_cents) / Decimal(hi_cents) - 1).quantize(
        _DIST_STEP, rounding=ROUND_HALF_UP
    )


def _breakout_days_recent(bars: list[dict[str, Any]], brk_cents: int) -> int:
    """数最近 3 根里有几根最高价达到突破位。

    功能：契约要求最近 3 个交易日里 3 根最高价都 ≥ `brk` 才算有效突破。

    参数：
        bars: 日 K 升序列表。
        brk_cents: 突破位（分）。

    返回：达标根数（0~3）。

    异常：无。

    副作用：无。
    """
    tail = bars[-config.RIGHTLONG_BREAK_DAYS :]
    return sum(1 for bar in tail if int(bar["high_cents"]) >= brk_cents)


def _volume_ratio(bars: list[dict[str, Any]]) -> Decimal:
    """算突破日的量比。

    功能：
        量比 = 突破日成交量 / 其前 5 根均量；突破日索引上限 `max(len − 60, 20)`
        （契约 `bday` 回溯上限），避免刚上市不久的票把索引算到负数。

    参数：
        bars: 日 K 升序列表。

    返回：量比（小数，保留 4 位）；分母为 0 或根数不足返回 0。

    异常：无。

    副作用：无。
    """
    floor_index = max(len(bars) - 60, 20)
    bday = min(floor_index, len(bars) - 1)
    if bday < VOL_BASE_BARS:
        return Decimal(0)
    base_bars = bars[bday - VOL_BASE_BARS : bday]
    base_sum = sum(int(bar["vol"]) for bar in base_bars)
    if base_sum <= 0:
        return Decimal(0)
    base_avg = Decimal(base_sum) / Decimal(VOL_BASE_BARS)
    return (Decimal(int(bars[bday]["vol"])) / base_avg).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


def _ma(bars: list[dict[str, Any]], window: int) -> Decimal:
    """算最近 `window` 根收盘均线（分）。

    功能：用于追高警示判据（收盘价高于 5 日均线多少个百分点）。

    参数：
        bars: 日 K 升序列表。
        window: 均线窗口根数。

    返回：均线值（分，两位小数）；根数不足返回 0。

    异常：无。

    副作用：无。
    """
    if len(bars) < window:
        return Decimal(0)
    total = sum(int(bar["close_cents"]) for bar in bars[-window:])
    return (Decimal(total) / Decimal(window)).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)


class RightLongTrader(TraderBase):
    """右侧长期持有交易员。

    功能：
        在可交易池里找"突破前高 + 量能确认 + 不追高"的票，按量比降序返回候选；
        止损价按 `close − 2×ATR14` 定，后续交由基类 `apply_stops` 的甲/乙规则执行。

    参数：无。
    返回：无。
    异常：无。
    副作用：无（只读数据端口）。
    """

    # 插件标识：元类据此派生 trader_id 与 display_name；类体里不许直接写这两个名字
    _plugin_name = "rightlong"

    def scan_candidates(self, as_of: date, data: DataPort) -> list[Candidate]:
        """挑出当日右长候选。

        功能：
            五道门依次过滤：板块前缀 → 日 K 根数 → 距 52 周高点距离 → 突破确认天数
            → 量比排序。追高只标不剔，写进理由文本。

        参数：
            as_of: 交易日。
            data: 只读数据端口。

        返回：候选列表，按量比降序；全部不合格返回空列表。

        异常：无（个股数据缺失即跳过）。

        副作用：无（只读）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        rows: list[tuple[Decimal, Candidate]] = []
        for item in data.pool(as_of_text):
            code = str(item.get("code", ""))
            name = str(item.get("name", ""))
            if not code or _is_excluded(code):
                continue
            if int(item.get("st", 0) or 0) == 1:
                continue
            # delist_phase 是标记列：'0'/'' 表示未进入退市整理，非 0 值才算退市整理股；
            # 不能直接判真值——字符串 '0' 在 Python 里是真值，直接判会把整池剔光
            delist_flag = str(item.get("delist_phase", "") or "").strip()
            if delist_flag not in ("", "0"):
                continue
            bars = data.bars(code, as_of_text, config.RIGHTLONG_MIN_BARS + 60)
            if len(bars) < config.RIGHTLONG_MIN_BARS:
                continue
            hi_lo = data.hi_lo_52w(code, as_of_text)
            if hi_lo is None:
                continue
            hi_cents = int(hi_lo[0])
            last_cents = int(bars[-1]["close_cents"])
            try:
                dist = _distance_to_high_pct(last_cents, hi_cents)
            except ValueError:
                continue
            if dist < Decimal(str(config.RIGHTLONG_MAX_DIST)):
                continue
            window = bars[
                -config.RIGHTLONG_BREAK_WINDOW_START : -config.RIGHTLONG_BREAK_WINDOW_END
            ]
            if not window:
                continue
            brk_cents = max(int(bar["high_cents"]) for bar in window)
            if _breakout_days_recent(bars, brk_cents) < config.RIGHTLONG_BREAK_DAYS:
                continue
            volr = _volume_ratio(bars)
            atr_cents = _atr14(bars)
            if atr_cents <= 0:
                continue
            stop_cents = int(
                (
                    Decimal(last_cents) - Decimal(config.STOP_ATR_MULTIPLE) * Decimal(atr_cents)
                ).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
            )
            ma5 = _ma(bars, 5)
            chase = ""
            if ma5 > 0:
                above_pct = (Decimal(last_cents) - ma5) / ma5 * Decimal(100)
                if above_pct > Decimal(str(config.RIGHTLONG_CHASE_ABOVE_MA5)):
                    chase = f"，追高警示：高于 5 日均线 {above_pct.quantize(_PRICE_STEP)} 个百分点"
            reason = (
                f"距 52 周高点 {dist * Decimal(100)}%，突破位 {brk_cents} 分，"
                f"量比 {volr}，止损价 {stop_cents} 分{chase}"
            )
            rows.append(
                (
                    volr,
                    Candidate(
                        code=code,
                        name=name,
                        reason=reason,
                        structure_cents=stop_cents,
                    ),
                )
            )
        rows.sort(key=lambda pair: pair[0], reverse=True)
        return [candidate for _, candidate in rows]

    def should_exit(self, holding: Holding, as_of: date, data: DataPort) -> ExitDecision | None:
        """右长不额外离场：止损全部交给基类的甲/乙规则。

        功能：
            右长的离场判据只有结构止损（甲三条线）与 5% 无条件线（乙），
            都在基类 `apply_stops` 里；插件层不补充理由，避免同一件事两处判定。

        参数：
            holding: 在手持仓（本方法不使用）。
            as_of: 交易日（本方法不使用）。
            data: 只读数据端口（本方法不使用）。

        返回：恒为 None。

        异常：无。

        副作用：无。
        """
        return None
