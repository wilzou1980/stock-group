"""右侧长期持有交易员：突破 + 量能确认 + 不追高。

功能：
    按 `spec.md` FR-069~FR-080 逐条实现筛选链：
    ①剔除科创板/北交所/退市/ST；②PE 缺失或 ≤ 0 剔除；③日 K 不足 130 根剔除；
    ④`dist = last/hi52 − 1`，`dist < −0.03` 剔除（即要求距 52 周高点不超过 3%）；
    ⑤近 120~6 根里的最高价作 `brk`，最近 3 根最高价全部 ≥ `brk` 才算有效突破，
    并从末根倒推连续 `high >= brk` 的最早一根作突破首日 `bday`（回溯上限
    `max(len−60, 20)`，`bday` 找不到即剔除）；⑥量比 `volr = bday 当日量 / 前 5 根均量`，
    按 `volr` 降序输出。
    另按"收盘价高于 5 日均线 5 个百分点以上"标追高警示文案（MA5 口径），**只进理由文本、
    不构成剔除**；五关的 ④ 是"距突破价 5 个百分点"（突破价口径），两者不是一回事，不得混用。
    返回前按五关（①突破确认天数 ②距高百分点 ③量能 ④距突破价 ⑤测度比）逐只过滤，
    命中任一关即剔除；①③④ 任何情况不豁免，②⑤ 在 newhigh（收盘 ≥ 52 周高点）时豁免。
    本插件只实现 `scan_candidates` 与 `should_exit`，其余一律继承基类
    （`test_plugin_boundary.py` 按 `vars(cls)` 逐项检查，类体里所以不能带类型注解，
    否则会多出 `__annotations__` 成员被判越权）。

参数：无。
返回：无。
异常：无（数据缺失的个股静默跳过，不猜）。
副作用：无（只读 DataPort，不写库）。

依据：`trader-contracts.md` §3.1、`spec.md` FR-069~FR-080。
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

# MA60 颈线的窗口根数（2026-12-31 裁定 #4）
_MA60_WINDOW: int = 60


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


def _volume_ratio(bars: list[dict[str, Any]], brk_cents: int) -> Decimal | None:
    """算突破日的量比。

    功能：
        按 FR-075/FR-077：突破首日 `bday` 从末根倒推连续 `high >= brk` 的最早一根，
        回溯下限 `max(len − 60, 20)`（倒推过程中不越下限）；`bday` 找不到返回 None 由
        调用方剔除。量比 = `bday` 当日成交量 / 其前 5 根均量（不足 5 根按实际根数取均；
        均量为 0 时返回 0，与旧脚本 `volr = k[bday]['vol']/avg5 if avg5 else 0` 一致）。

    参数：
        bars: 日 K 升序列表。
        brk_cents: 突破位（分），倒推连续站上它的那一段。

    返回：量比（小数，保留 4 位）；`bday` 找不到返回 None。

    异常：无。

    副作用：无。
    """
    floor_index = max(len(bars) - 60, 20)
    bday: int | None = None
    i = len(bars) - 1
    # 倒推连续 high >= brk 的最早一根作突破首日；i 只允许停在 floor_index 之上
    while i > floor_index and int(bars[i]["high_cents"]) >= brk_cents:
        bday = i
        i -= 1
    if bday is None:
        return None
    if bday < VOL_BASE_BARS:
        return Decimal(0)
    # bday 的索引下限是 20，故往前 5 根必然存在；仍按旧脚本 max(bday-5, 0) 兜底
    base_bars = bars[max(bday - VOL_BASE_BARS, 0) : bday]
    base_sum = sum(int(bar["vol"]) for bar in base_bars)
    if base_sum <= 0:
        return Decimal(0)
    base_avg = Decimal(base_sum) / Decimal(max(len(base_bars), 1))
    return (Decimal(int(bars[bday]["vol"])) / base_avg).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


def _pe_positive(indicators: dict[str, Any] | None) -> bool:
    """判断财务指标里的 PE(TTM) 是否为正数。

    功能：
        按 FR-069 的池过滤链「剔 PE 缺失或 PE ≤ 0」：取 `indicators()` 返回的
        `pe_ttm` 原值，空串 / None / 非数字 / 非有限值 / 非正数都判为不合格（剔除）。
        不读 `pct_local` 的 `pe_reliable` 列——该列只约束估值分位可信度，
        不约束 PE 正负；PE 正负以 `indicators_<d>.csv` 的 `pe_ttm` 为准。

    参数：
        indicators: `DataPort.indicators()` 的返回值；None 表示当日无该股指标。

    返回：True 表示 PE 为正可保留；False 表示应剔除。

    异常：无（解析失败按缺失处理）。

    副作用：无。
    """
    if not indicators:
        return False
    raw = indicators.get("pe_ttm")
    if raw is None or str(raw).strip() == "":
        return False
    try:
        value = Decimal(str(raw).strip())
    except (ArithmeticError, ValueError):
        return False
    if not value.is_finite():
        return False
    return value > 0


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
    return (Decimal(total) / Decimal(window)).quantize(
        _PRICE_STEP, rounding=ROUND_HALF_UP
    )


def ma60_neckline_cents(bars: list[dict[str, Any]]) -> int:
    """算右长 MA60 颈线价（分）；不足 60 根返回 0（不设线）。

    功能：
        2026-12-31 裁定 #4：右长颈线 = 近 60 根日 K 收盘均值（含当日），
        四舍五入到 0.01 元刻度。候选层与持仓层共用本函数，同一算法。
        不棘轮（每日按当日 bars 重算，不取历史更大值）。

    参数：
        bars: 日 K 升序列表（已按 as_of 截断）。

    返回：
        颈线价（分）；len(bars) < 60 返回 0（不设线，不得用不足 60 根
        的均值）。

    异常：无。

    副作用：无（纯计算）。
    """
    if len(bars) < _MA60_WINDOW:
        return 0
    total = sum(int(bar["close_cents"]) for bar in bars[-_MA60_WINDOW:])
    # close_cents 已是分，均值再用 0.01 元（=1 分）刻度四舍五入即得整数分，
    # 不可再乘 100：600941 的 60 根均值 10325.2 分取整就是 10325 分（需求 A-04）
    mean = (Decimal(total) / Decimal(_MA60_WINDOW)).quantize(
        _PRICE_STEP, rounding=ROUND_HALF_UP
    )
    return int(mean)


def _five_gates_hits(
    last_cents: int,
    hi_cents: int,
    brk_cents: int,
    stop_cents: int,
    volr: Decimal,
) -> tuple[str, ...]:
    """算五关②③④⑤中命中了哪几关。

    功能：
        按契约 §1.2 逐字实现四道判定（①突破确认天数已在 `scan_candidates` 内实现，不在此重复）：
        ② `(not newhigh) and dist > -2.0`（dist 为百分点，非小数）；
        ③ `volr < 1.3`；④ `above5 > 5.0`（相对突破价，非 MA5）；
        ⑤ `(not newhigh) and meas < 1.5`（`room=(hi-last)/last`、`risk=(last-stop)/last`、
        `risk<=0` 时 `meas=0`）。②⑤ 在 `newhigh` 时豁免，①③④ 任何情况不豁免。
        所有比率用未取整原值比较，不先 quantize 到两位小数；本函数只返回内部判定结果，
        不写入 `Candidate`、不进报告（Q-7 本轮不出卡点明细）。

    参数：
        last_cents: 当日收盘价（分）。
        hi_cents: 52 周最高价（分）。
        brk_cents: 突破价（分，bars[-120:-6] 的最高价）。
        stop_cents: 结构止损价（分，复用调用方已算值，不另算 ATR）。
        volr: 量比（已由 `_volume_ratio` 算出）。

    返回：命中的关卡编号元组（如 `("②","④","⑤")`）；空元组表示四关全过。

    异常：无（价格非正时按最严格口径返回四关全中，交由调用方剔除）。

    副作用：无。
    """
    if last_cents <= 0 or hi_cents <= 0 or brk_cents <= 0:
        return ("②", "③", "④", "⑤")
    newhigh = last_cents >= hi_cents
    last = Decimal(last_cents)
    hits: list[str] = []
    # ② 距高百分点：用未取整原值算，避免 _distance_to_high_pct 的小数口径被误比
    dist_pct = (last / Decimal(hi_cents) - 1) * Decimal(100)
    if (not newhigh) and dist_pct > config.RIGHTLONG_NEAR_HIGH_PTS:
        hits.append("②")
    # ③ 量能下限：任何情况不豁免，volr 为 4 位精度原值，不取整到两位
    if volr < config.RIGHTLONG_MIN_VOLUME_RATIO:
        hits.append("③")
    # ④ 距突破价百分点：相对 brk，绝非 MA5 文案口径，且不豁免
    above5 = (last / Decimal(brk_cents) - 1) * Decimal(100)
    if above5 > config.RIGHTLONG_MAX_ABOVE_BREAKOUT:
        hits.append("④")
    # ⑤ 测度比：room/risk，risk<=0 记 0；newhigh 豁免
    room = (Decimal(hi_cents) - last) / last
    risk = (last - Decimal(stop_cents)) / last
    meas = room / risk if risk > 0 else Decimal(0)
    if (not newhigh) and meas < config.RIGHTLONG_MIN_MEASURE:
        hits.append("⑤")
    return tuple(hits)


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
            按 FR-069~FR-080 依次过滤：板块前缀 → ST → 退市整理 → PE 缺失或 ≤ 0
            → 日 K 根数 → 距 52 周高点距离 → 突破确认天数 → 突破首日 bday → 量比排序。
            追高文案只标不剔（MA5 口径），写进理由文本；④ 距突破价 5 个百分点是突破价口径，
            与 MA5 文案不是一回事。之后按五关逐只过滤（①已在上方实现，②③④⑤在 stop_cents 后判定），
            命中任一关即剔除，不 append。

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
            # 简称以「退」结尾同样按退市整理剔除（FR-069 的西半个条件）
            if name.strip().endswith("退"):
                continue
            # PE 缺失或 ≤ 0 的票不进右长池（FR-069）；取值来源为财务指标表的 pe_ttm
            if not _pe_positive(data.indicators(code, as_of_text)):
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
            volr = _volume_ratio(bars, brk_cents)
            if volr is None:
                continue
            atr_cents = _atr14(bars)
            if atr_cents <= 0:
                continue
            stop_cents = int(
                (
                    Decimal(last_cents)
                    - Decimal(config.STOP_ATR_MULTIPLE) * Decimal(atr_cents)
                ).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
            )
            # 五关②③④⑤：任一关命中即剔除（①突破确认天数已在上方实现，保留不改）
            if _five_gates_hits(last_cents, hi_cents, brk_cents, stop_cents, volr):
                continue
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
                        # 2026-12-31 裁定 #4：颈线取当日 MA60（不足 60 根为 0，不设线）
                        neckline_cents=ma60_neckline_cents(bars),
                    ),
                )
            )
        rows.sort(key=lambda pair: pair[0], reverse=True)
        return [candidate for _, candidate in rows]

    def should_exit(
        self, holding: Holding, as_of: date, data: DataPort
    ) -> ExitDecision | None:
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
