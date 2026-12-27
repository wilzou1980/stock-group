"""右侧交易员：底部形态突破 + 分级（只买 A 级）。

功能：
    按 `trader-contracts.md` §三（`RightTrader`）与原脚本 `scan_core.py`
    实现筑底突破颈线策略的完整漏斗：
    ⓪**资格过滤**（原 `scan_core.py:136-161`，顺序不可调换）：ST 剔除 →
       退市整理股剔除 → **亏损股剔除**（`np_ttm < 0` 或 `np_kcf_ttm < 0`，
       任一字段空值记 missing 一并剔除，不默认放行）。这三道过滤决定了
       「谁能进入形态扫描」，必须在取 K 线之前做完；
    ①**52 周低点过滤**：当日收盘相对含当日往回最多 250 根的最低价涨幅
       超过 `RIGHT_POOL_MAX_RATIO`（15%）者直接出池（原 `scan_core.py:191-196`）；
    ②形态识别：250 根窗口内找 pivot（左右各 3 根），低点串成底座链，
       串底三约束为波幅 ≤ `RIGHT_BOT_DEV`、相邻底间隔 ≥ `RIGHT_MIN_GAP`、
       反弹幅度 ≥ `RIGHT_MIN_REB`，颈线取链内最高 pivot 高点；
    ③突破确认三条件：连续 `RIGHT_BREAK_DAYS` 日收盘高于颈线、突破新鲜、
       且该 3 日收盘最小值仍高于颈线；
    ④右侧确认六条分级：①MA20 上方且 MA20 向上 ②MA60 上方 ③量比 ≥ 1.5
       ④有效突破 ⑤MACD 金叉（DIF > DEA）⑥距颈线 ≤ 8%；
       满足 6 条为 A、≥4 为 B、≥2 为 C，其余 D；**只买 A 级**。

参数：无。
返回：无。
异常：无（个股数据不足静默跳过并计入漏斗统计）。
副作用：无（只读 DataPort，不写库）。

依据：`trader-contracts.md` §三 ③、§三 验收（二期）、`spec.md` FR-046~FR-050，
     原脚本 `D:\\AI文档\\BOT\\groups\\股票投资组\\右侧交易员\\data\\scan_core.py`。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from stockgroup import config
from stockgroup.account.models import OP_TYPE_TAKE_PROFIT, Holding
from stockgroup.traders.base import Candidate, DataPort, ExitDecision, TraderBase

# 分档字母：只买 A，B/C/D 仅进对账统计，不进候选
TIER_A: str = "A"
TIER_B: str = "B"
TIER_C: str = "C"
TIER_D: str = "D"

# 移动止盈的触发来源名，进报告与 `ExitDecision.source`（与「乙-5%线」「甲-…」同一风格）
SOURCE_TRAILING_TAKE_PROFIT: str = "插件-移动止盈"

# 移动止盈取历史日 K 的根数：库内单只最多 640 根（data/fetch.py KLINE_DAYS），
# 足够覆盖整个持仓期；DataPort.bars 的 count<=0 返回空列表，故必须传正数
_EXIT_LOOKBACK_BARS: int = 640

# 分档阈值：满足 6 条为 A、≥4 为 B、≥2 为 C，其余 D
TIER_A_HITS: int = 6
TIER_B_HITS: int = 4
TIER_C_HITS: int = 2

# 右侧确认六条：量比下限（原 scan_core.py:8 的 VOL_RATIO）
RIGHT_VOL_RATIO: Decimal = Decimal("1.5")

# 右侧确认六条：距颈线上限比例（原 scan_core.py:8 的 NEAR_NECK）
RIGHT_NEAR_NECK: Decimal = Decimal("0.08")

# 形态最短历史根数：原 scan_core.py:8 的 SHAPE_WIN 加 5（`len(bars) < SHAPE_WIN + 5`）
RIGHT_MIN_BARS: int = config.RIGHTLONG_MIN_BARS + 5

# 比例刻度：波幅与反弹幅度保留 4 位小数
_RATIO_STEP: Decimal = Decimal("0.0001")

# 乘法用的单位 1，与比例相加得到 1+pct、相减得到 1-pct
_ONE: Decimal = Decimal(1)

# MACD 快线、慢线与信号线的平滑系数（原 scan_core.py:106-117 的固定值）
_MACD_FAST_ALPHA: Decimal = Decimal(2) / Decimal(13)
_MACD_SLOW_ALPHA: Decimal = Decimal(2) / Decimal(27)
_MACD_SIGNAL_ALPHA: Decimal = Decimal("0.2")

# 亏损股资格过滤的两列：原脚本 `scan_core.py:48` 的 `load_np_ttm` 取的就是这两列
_NP_COLUMN: str = "np_ttm"
_NP_KCF_COLUMN: str = "np_kcf_ttm"

# 财务表里表示「空值」的字面量：与原脚本 `scan_core.py:32-34` 的 `_fnum` 同一套
_EMPTY_FIN_VALUES: tuple[str, ...] = ("", "-", "nan", "NaN")


def _fin_decimal(value: Any) -> Decimal | None:
    """把财务字段原值转成 Decimal，空值或非法值返回 None。

    功能：
        亏损判定只比正负，但**必须走 Decimal**：内置 float 解析会让
        `-0.0000001` 这类微小负数与 0 比较时失真，且违反《代码编写规范》
        的「金额与财务数值一律 Decimal」。空值与非法文本统一返回 None，
        由调用方按「缺失即剔除」处理——不静默补 0（补 0 等于默认放行）。

    参数：
        value: 字段原值，可能是 str / int / Decimal / None。

    返回：Decimal；空值（`''` / `'-'` / `'nan'` / `'NaN'`）或无法解析时返回 None。

    异常：无（解析失败被捕获并转成 None）。

    副作用：无。
    """
    text = str(value if value is not None else "").strip()
    if text in _EMPTY_FIN_VALUES:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def _loss_flags(indicators: dict[str, Any] | None) -> tuple[bool, bool, bool]:
    """判定一只股票的亏损股资格（判据逐字照抄原脚本 `scan_core.py:144-161`）。

    功能：
        判据原文：「`np_ttm < 0` **或** `np_kcf_ttm < 0` 均不合格；任一字段为
        空 → 记为 missing 并剔除（**不默认放行**）」。
        一只票可以同时命中「净利润为负」与「扣非为负」，两个标记各自独立返回，
        便于在漏斗统计里分别计数说明是哪种为负。

    参数：
        indicators: `DataPort.indicators()` 返回的财务指标字典；None 表示取不到。

    返回：(是否缺字段, 净利润是否为负, 扣非净利是否为负)。
        第 1 项为 True 时后两项恒为 False（缺数据不下结论）。

    异常：无。

    副作用：无。
    """
    if not indicators:
        return True, False, False
    np_ttm = _fin_decimal(indicators.get(_NP_COLUMN))
    np_kcf = _fin_decimal(indicators.get(_NP_KCF_COLUMN))
    # 任一为空都按缺数据处理：不拿单项去猜另一项
    if np_ttm is None or np_kcf is None:
        return True, False, False
    return False, np_ttm < 0, np_kcf < 0


def _pivot_indexes(
    bars: list[dict[str, Any]], span: int
) -> tuple[list[int], list[int]]:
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
        low = int(bars[index]["low_cents"])
        high = int(bars[index]["high_cents"])
        if all(
            low <= int(bars[j]["low_cents"])
            for j in range(index - span, index + span + 1)
        ):
            lows.append(index)
        if all(
            high >= int(bars[j]["high_cents"])
            for j in range(index - span, index + span + 1)
        ):
            highs.append(index)
    return lows, highs


def _shape_at(bars: list[dict[str, Any]], end_index: int) -> tuple[int, int] | None:
    """在 `end_index` 当日的 250 根窗口内找底座与颈线。

    功能：
        逐位移照原脚本 `scan_core.py:63-103` 的 `shape_at`：
        窗口取 `bars[max(0, end_index - 249) : end_index + 1]`（含当日往回最多 250 根），
        在窗口内找 pivot，再从每个起点向后延伸底链（间隔、波幅、反弹三约束），
        取「链长最大、同长取颈线最高」的那一组的颈线价与底数。

    参数：
        bars: 日 K 升序列表（全量或已截断均可，窗口按 `end_index` 回溯）。
        end_index: 当日在该列表中的下标。

    返回：(颈线价分, 底数)；无有效底座返回 None。

    异常：无。

    副作用：无。
    """
    if end_index < 0 or end_index >= len(bars):
        return None
    # 窗口起点：含当日往回最多 250 根
    window_start = max(0, end_index - (config.RIGHT_WINDOW_BARS - 1))
    window = bars[window_start : end_index + 1]
    low_offsets, high_offsets = _pivot_indexes(window, config.RIGHT_PIVOT_SPAN)
    lows = [i + window_start for i in low_offsets]
    highs = [i + window_start for i in high_offsets]
    if len(lows) < 2:
        return None
    best: tuple[int, int] | None = None
    for start in range(len(lows) - 1):
        chain: list[int] = [lows[start]]
        for step in range(start + 1, len(lows)):
            prev_index, cur_index = lows[step - 1], lows[step]
            # 约束：相邻底间隔不足 MIN_GAP 根则跳过（不重置链）
            if cur_index - prev_index < config.RIGHT_MIN_GAP:
                continue
            # 约束：后一个底比前一个底高出超过 BOT_DEV 则重新起链
            if bars[cur_index]["low_cents"] > bars[prev_index]["low_cents"] * (
                _ONE + config.RIGHT_BOT_DEV
            ):
                chain = [cur_index]
                continue
            between = [h for h in highs if prev_index < h < cur_index]
            if not between:
                chain = [cur_index]
                continue
            highest = max(between, key=lambda h: int(bars[h]["high_cents"]))
            base_low = min(
                int(bars[prev_index]["low_cents"]), int(bars[cur_index]["low_cents"])
            )
            if base_low <= 0:
                chain = [cur_index]
                continue
            # 约束：两个底之间的反弹幅度不足 MIN_REB 则重新起链
            rebound = (
                Decimal(int(bars[highest]["high_cents"])) / Decimal(base_low) - _ONE
            )
            if rebound < config.RIGHT_MIN_REB:
                chain = [cur_index]
                continue
            chain.append(cur_index)
        if len(chain) < 2:
            continue
        necklines: list[int] = []
        for position in range(len(chain) - 1):
            prev_index, cur_index = chain[position], chain[position + 1]
            between = [h for h in highs if prev_index < h < cur_index]
            if between:
                necklines.append(max(int(bars[h]["high_cents"]) for h in between))
        if not necklines:
            continue
        candidate = (len(chain), max(necklines))
        if best is None or candidate > best:
            best = candidate
    if best is None:
        return None
    return best[1], best[0]


def _breakout_confirmed(
    bars: list[dict[str, Any]], end_index: int, neckline_cents: int
) -> bool:
    """判断颈线突破是否成立（原脚本的三道检查）。

    功能：
        ①连续 `RIGHT_BREAK_DAYS` 个交易日收盘高于颈线；
        ②突破新鲜：`end_index - RIGHT_BREAK_DAYS` 当日形态必须存在，
           且那日收盘不高于那日的颈线（原脚本 fail-closed：形态不存在即不算新鲜）；
        ③该 `RIGHT_BREAK_DAYS` 日的**收盘最小值**仍高于颈线
           （原脚本 `scan_core.py:216` 用的是收盘价，不是最低价）。

    参数：
        bars: 日 K 升序列表。
        end_index: 当日下标。
        neckline_cents: 颈线价（分）。

    返回：True 表示三条件全过。

    异常：无。

    副作用：无。
    """
    days = config.RIGHT_BREAK_DAYS
    if neckline_cents <= 0 or end_index - days < 0:
        return False
    tail = bars[end_index - days + 1 : end_index + 1]
    if len(tail) != days:
        return False
    # ①连续 days 日收盘高于颈线
    if not all(int(bar["close_cents"]) > neckline_cents for bar in tail):
        return False
    # ②突破要新鲜：days 日之前那天形态必须存在且当时收盘仍在颈线下
    earlier_index = end_index - days
    earlier_shape = _shape_at(bars, earlier_index)
    if earlier_shape is None:
        return False
    earlier_neckline = earlier_shape[0]
    if int(bars[earlier_index]["close_cents"]) > earlier_neckline:
        return False
    # ③该 days 日收盘最小值仍高于颈线
    return min(int(bar["close_cents"]) for bar in tail) > neckline_cents


def _macd(closes: list[Decimal]) -> tuple[list[Decimal], list[Decimal]]:
    """算 MACD 的 DIF 与 DEA（原脚本 `scan_core.py:106-117` 的递推式）。

    功能：
        用指数平滑递推：EMA12 系数 2/13、EMA26 系数 2/27、DEA 对 DIF 取 0.2 平滑；
        首值直接取首根收盘价（与原脚本一致）。全程用 Decimal，
        避免 float 累积误差导致 `DIF > DEA` 的临界判定在平台上不一致。

    参数：
        closes: 收盘价序列（元，非金额口径的指标中间量）。

    返回：(DIF 序列, DEA 序列)，长度与入参相同。

    异常：无。

    副作用：无。
    """
    ema_fast: list[Decimal] = []
    ema_slow: list[Decimal] = []
    prev_fast: Decimal | None = None
    prev_slow: Decimal | None = None
    for close in closes:
        prev_fast = (
            close
            if prev_fast is None
            else close * _MACD_FAST_ALPHA + prev_fast * (_ONE - _MACD_FAST_ALPHA)
        )
        prev_slow = (
            close
            if prev_slow is None
            else close * _MACD_SLOW_ALPHA + prev_slow * (_ONE - _MACD_SLOW_ALPHA)
        )
        ema_fast.append(prev_fast)
        ema_slow.append(prev_slow)
    dif = [fast - slow for fast, slow in zip(ema_fast, ema_slow, strict=True)]
    dea: list[Decimal] = []
    prev_dea: Decimal | None = None
    for value in dif:
        prev_dea = (
            value
            if prev_dea is None
            else value * _MACD_SIGNAL_ALPHA + prev_dea * (_ONE - _MACD_SIGNAL_ALPHA)
        )
        dea.append(prev_dea)
    return dif, dea


def _grade_at(
    bars: list[dict[str, Any]], end_index: int, neckline_cents: int, breakout_ok: bool
) -> tuple[str, int]:
    """按右侧确认六条给当日分档。

    功能：
        六条：①收盘 > MA20 且 MA20 向上；②收盘 > MA60；③量比 ≥ 1.5；
        ④有效突破（由调用方传入，避免重复计算形态）；⑤DIF > DEA；
        ⑥距颈线 ≤ 8%。满足 6 条为 A、≥4 为 B、≥2 为 C，其余 D。

    参数：
        bars: 日 K 升序列表（需至少 60 根历史，调用方已保证）。
        end_index: 当日下标。
        neckline_cents: 颈线价（分）。
        breakout_ok: 有效突破是否成立（第④条）。

    返回：(分档字母, 满足条数)。

    异常：无。

    副作用：无。
    """
    closes = [Decimal(int(bar["close_cents"])) for bar in bars[: end_index + 1]]
    vols = [Decimal(int(bar.get("vol", 0) or 0)) for bar in bars[: end_index + 1]]
    short_window = config.MA_SHORT_WINDOW
    long_window = config.MA_LONG_WINDOW
    # 第①条：收盘 > MA20 且 MA20 向上
    hits = 0
    if len(closes) >= short_window + 1:
        ma_short = sum(closes[-short_window:]) / Decimal(short_window)
        ma_short_prev = sum(closes[-short_window - 1 : -1]) / Decimal(short_window)
        if closes[-1] > ma_short > ma_short_prev:
            hits += 1
    # 第②条：收盘 > MA60
    if len(closes) >= long_window:
        ma_long = sum(closes[-long_window:]) / Decimal(long_window)
        if closes[-1] > ma_long:
            hits += 1
    # 第③条：量比 ≥ 1.5（当日量 ÷ 前 20 日均量，不含当日）
    vol_ratio = Decimal(0)
    if len(vols) >= short_window + 1:
        base = sum(vols[-short_window - 1 : -1]) / Decimal(short_window)
        if base > 0:
            vol_ratio = vols[-1] / base
    if vol_ratio >= RIGHT_VOL_RATIO:
        hits += 1
    # 第④条：有效突破
    if breakout_ok:
        hits += 1
    # 第⑤条：MACD 金叉（DIF > DEA）
    dif, dea = _macd(closes)
    if dif and dea and dif[-1] > dea[-1]:
        hits += 1
    # 第⑥条：距颈线 ≤ 8%
    if neckline_cents > 0:
        gap = closes[-1] / Decimal(neckline_cents) - _ONE
        if gap <= RIGHT_NEAR_NECK:
            hits += 1
    return _tier_of(hits), hits


def _tier_of(hits: int) -> str:
    """按满足条数给分档字母。

    功能：6 条全满足为 A；≥4 为 B；≥2 为 C；其余 D。

    参数：
        hits: 满足的条数（0~6）。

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


def _fifty_two_week_window(
    bars: list[dict[str, Any]], end_index: int
) -> list[dict[str, Any]]:
    """取 52 周窗口（含当日往回最多 250 根）。

    功能：
        与原脚本 `scan_core.py:191-192` 的 `bars[max(0, t - 249) : t + 1]` 完全一致：
        **不是**「250 个交易日之前的 52 周」，而是「含当日、最多回溯 250 根」。

    参数：
        bars: 日 K 升序列表。
        end_index: 当日下标。

    返回：窗口内的 K 线列表（可能不足 250 根）。

    异常：无。

    副作用：无。
    """
    return bars[max(0, end_index - (config.RIGHT_WINDOW_BARS - 1)) : end_index + 1]


def scan_shape_pool(
    as_of: date, data: DataPort
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """跑右交全漏斗，返回分档明细与漏斗统计（供对账与候选生成共用）。

    功能：
        先按三道资格过滤建出参与形态扫描的集合（ST → 退市整理 → 亏损股），
        再逐只走「52 周低点过滤 → 形态识别 → 突破确认 → 六条分级」，
        与候选生成走**同一份实现**，保证「候选」与「对账数字」不会两套口径。

        三道资格过滤的顺序与原脚本 `scan_core.py:136-161` 一致，且**必须**在
        「取 K 线 + 52 周低点过滤」之前——它改变的是「参与形态扫描的股票集合」，
        不是某只票的形态判定。亏损股判定见 `_loss_flags`：`np_ttm < 0` 或
        `np_kcf_ttm < 0` 剔除，任一字段空值也剔除（不默认放行）。

    参数：
        as_of: 交易日。
        data: 只读数据端口。

    返回：(分档明细列表, 漏斗统计字典)。明细每项含
          code/name/close_cents/neckline_cents/grade/hits/breakout。
          统计字典的键与原脚本 `scan_core.py:164-169` 对齐：
          `total`（**剔 ST/退市后**的只数，契约漏斗第 1 项）、`st_excluded`、
          `delist_excluded`、`loss_excluded`、`np_missing`、`loss_np_neg`、
          `loss_kcf_neg`、`qual`，以及下限各段 `no_data` / `too_short` /
          `pool_out` / `no_shape` / `no_break` / `graded` / `tier_a~d`。

    异常：无（个股数据缺失即跳过并计数）。

    副作用：无（只读）。
    """
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
    # 多取 BREAK_DAYS 根：让「当日窗口」与「BREAK_DAYS 日前的窗口」都能凑满 250 根，
    # 与原脚本在完整历史上切出的两个窗口等长，否则 fresh 判定会因窗口变短而偏
    request_bars = config.RIGHT_WINDOW_BARS + config.RIGHT_BREAK_DAYS + 10
    rows: list[dict[str, Any]] = []
    # 漏斗统计：键名与原脚本 stat 对齐，便于逐项对账
    stat: dict[str, int] = {
        "total": 0,
        "st_excluded": 0,
        "delist_excluded": 0,
        "loss_excluded": 0,
        "np_missing": 0,
        "loss_np_neg": 0,
        "loss_kcf_neg": 0,
        "qual": 0,
        "no_data": 0,
        "too_short": 0,
        "pool_out": 0,
        "no_shape": 0,
        "no_break": 0,
        "graded": 0,
        "tier_a": 0,
        "tier_b": 0,
        "tier_c": 0,
        "tier_d": 0,
    }
    # 准备阶段先按「ST → 退市 → 亏损」三道资格过滤建出 qual 集合，
    # 再进形态主循环——与原脚本 `scan_core.py:136-173` 的顺序一致。
    # 这一顺序不是风格问题：亏损过滤改变的是「参与形态扫描的股票集合」，
    # 若在循环里逐只判，统计次序会与契约漏斗的逐级减法对不上。
    qualified: list[dict[str, Any]] = []
    for item in data.pool(as_of_text):
        code = str(item.get("code", ""))
        if not code:
            continue
        # ST 与退市整理股不参与（与右长同口径，均有池字段兜底）
        if int(item.get("st", 0) or 0) == 1:
            stat["st_excluded"] += 1
            continue
        # delist_phase 是标记列：'0'/'' 表示未进入退市整理，非 0 值才算退市整理股；
        # 不能直接判真值，否则字符串 '0' 会被当成已退市，整池被误剔
        delist_flag = str(item.get("delist_phase", "") or "").strip()
        if delist_flag not in ("", "0"):
            stat["delist_excluded"] += 1
            continue
        qualified.append(item)
    # 亏损股资格过滤：np_ttm<0 或 np_kcf_ttm<0 剔除；任一字段空值记 missing 并剔除
    # （判据逐字照抄原脚本 `scan_core.py:144-161`，不默认放行）
    loss_codes: set[str] = set()
    missing_codes: set[str] = set()
    for item in qualified:
        code = str(item.get("code", ""))
        is_missing, np_neg, kcf_neg = _loss_flags(data.indicators(code, as_of_text))
        if is_missing:
            missing_codes.add(code)
            continue
        if np_neg:
            stat["loss_np_neg"] += 1
        if kcf_neg:
            stat["loss_kcf_neg"] += 1
        if np_neg or kcf_neg:
            loss_codes.add(code)
    stat["loss_excluded"] = len(loss_codes)
    stat["np_missing"] = len(missing_codes)
    # 注意：`total` 沿契约口径只计到「剔 ST / 退市后」的 4,424，不把 ST 与退市算进去
    stat["total"] = len(qualified)
    for item in qualified:
        code = str(item.get("code", ""))
        name = str(item.get("name", ""))
        if code in loss_codes or code in missing_codes:
            continue
        stat["qual"] += 1
        bars = data.bars(code, as_of_text, request_bars)
        if not bars:
            stat["no_data"] += 1
            continue
        end_index = len(bars) - 1
        # 当日无 K（停牌或数据缺失）按无数据处理，与原脚本 `date not in idx` 一致
        if str(bars[end_index].get("trade_date", "")) != as_of_text:
            stat["no_data"] += 1
            continue
        # 历史不足：len < SHAPE_WIN + 5，或当日下标 < SHAPE_WIN
        if len(bars) < RIGHT_MIN_BARS or end_index < config.RIGHTLONG_MIN_BARS:
            stat["too_short"] += 1
            continue
        # ①52 周低点过滤：收盘相对 52 周最低价涨幅超过 15% 直接出池
        window = _fifty_two_week_window(bars, end_index)
        low_52w = min(int(bar["low_cents"]) for bar in window)
        if low_52w <= 0:
            stat["no_data"] += 1
            continue
        close_cents = int(bars[end_index]["close_cents"])
        # 必须用 Decimal 而非 float：这只票正好落在判据边界上，float 结果不可靠。
        # 002958 青农商行 2026-12-03 收盘 299 分、52 周最低 260 分，涨幅精确等于 15%，
        # 策略定稿写的是「≤15%」闭区间，应留池。三种算法实测：
        #   分单位除法 299/260-1        -> 0.1499999999999999（< 0.15，留池，碰巧对）
        #   元单位除法 (299/100)/(260/100)-1 -> 0.15000000000000013（> 0.15，误剔）
        #   元单位乘法 299/100 > (260/100)*1.15=2.9899999999999998 -> 真（误剔，旧脚本走这条）
        # 即 float 的结论随单位与写法反转，只有 Decimal 恒得 0.15 且 0.15 > 0.15 为假。
        # 旧脚本因乘法式误剔得 1141；用户 2026-12-09 拍板以 1142 为准，
        # 依据 docs/决策/裁定_20261209_右交形态池基准.md。本行不是 bug，请勿改回 float。
        rise = Decimal(close_cents) / Decimal(low_52w) - _ONE
        if rise > config.RIGHT_POOL_MAX_RATIO:
            stat["pool_out"] += 1
            continue
        # ②形态识别
        shape = _shape_at(bars, end_index)
        if shape is None:
            stat["no_shape"] += 1
            continue
        neckline_cents = shape[0]
        # ③突破确认
        breakout_ok = _breakout_confirmed(bars, end_index, neckline_cents)
        if not breakout_ok:
            stat["no_break"] += 1
        # ④六条分级（未突破的也进分档统计，与报告的「形态池」同口径）
        grade, hits = _grade_at(bars, end_index, neckline_cents, breakout_ok)
        stat["graded"] += 1
        stat["tier_" + grade.lower()] += 1
        rows.append(
            {
                "code": code,
                "name": name,
                "close_cents": close_cents,
                "low_52w_cents": low_52w,
                "neckline_cents": neckline_cents,
                "bottom_count": shape[1],
                "breakout": breakout_ok,
                "hits": hits,
                "grade": grade,
            }
        )
    return rows, stat


class RightTrader(TraderBase):
    """右侧交易员。

    功能：
        找底座形态突破的票并分级，**只把 A 级放进候选**；
        B/C/D 级只出现在 `scan_shape_pool` 的对账明细里，不进候选。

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
            调 `scan_shape_pool` 走完整漏斗（含 52 周低点过滤），再筛出 A 级；
            候选的 `structure_cents` 放颈线价，供基类的颈线止损使用。

        参数：
            as_of: 交易日。
            data: 只读数据端口。

        返回：A 级候选列表；无 A 级返回空列表。

        异常：无（个股数据不足即跳过）。

        副作用：无（只读）。
        """
        rows, _ = scan_shape_pool(as_of, data)
        candidates: list[Candidate] = []
        for row in rows:
            if row["grade"] != TIER_A:
                continue
            neckline_cents = int(row["neckline_cents"])
            reason = (
                f"底座 {int(row['bottom_count'])} 个低点，颈线 {neckline_cents} 分，"
                f"六条过 {int(row['hits'])}，分档 {TIER_A}"
            )
            candidates.append(
                Candidate(
                    code=str(row["code"]),
                    name=str(row["name"]),
                    reason=reason,
                    tier=TIER_A,
                    structure_cents=neckline_cents,
                )
            )
        return candidates

    def should_exit(
        self, holding: Holding, as_of: date, data: DataPort
    ) -> ExitDecision | None:
        """右交移动止盈（第一优先离场，契约 §2.8② 与 §五 Q-32）。

        功能：
            按已拍板定义逐字判定：
            `activate = 存在某一日 close >= buy_cost_px * 1.03`（看收盘，含费成本价）；
            `peak_high = max(bar.high) for 建仓日 ~ 当日`（参照价取盘中最高价）；
            `trigger = activate and (当日 close <= peak_high * 0.97)`（回撤也用收盘判）。
            两者都成立时返回 `ExitDecision`：`price_cents=None`、`deferred=True`，
            表示次日开盘价卖出全部；`op_type` 记 `止盈`、`close_reason` 留 None
            （Q-36：止盈类不填 close_reason，只用 reason 写清是哪一道）。
            金额比较全用整数分交叉相乘（×100 / ×103 / ×97），不用 float、不引入误差。
            结构止损与 5% 线仍在基类甲/乙规则，本方法不重复判定。

        参数：
            holding: 在手持仓（用 code、buy_date、cost_px_cents）。
            as_of: 交易日。
            data: 只读数据端口（用 `bars(code, as_of_text, count)`）。

        返回：触发返回离场判定；未激活或未回撤返回 None。

        异常：无（取不到日 K 或持仓期内无 K 线一律返回 None，不猜）。

        副作用：无（只读数据端口）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        # 取库内单只可容纳的最大根数（640，见 data/fetch.py KLINE_DAYS），覆盖整个持仓期；
        # DataPort.bars 的 count<=0 返回空列表，故必须传正数
        bars = data.bars(holding.code, as_of_text, _EXIT_LOOKBACK_BARS)
        # 只保留建仓日及之后的 K 线：建仓前的盘中高点不算持仓期间峰值
        held_bars = [
            b for b in bars if str(b.get("trade_date", "")) >= str(holding.buy_date)
        ]
        if not held_bars:
            return None
        # 当日必须真有 K 线：停牌日无当日收盘价，不拿前一日凑（与 forceexit 同一纪律）
        if str(held_bars[-1].get("trade_date", "")) != as_of_text:
            return None
        cost_px_cents = int(holding.cost_px_cents)
        # 激活：持仓期内存在某一日收盘 >= 含费成本价 × 1.03（交叉相乘避免小数误差）
        activated = any(
            int(b["close_cents"]) * 100 >= cost_px_cents * 103 for b in held_bars
        )
        if not activated:
            return None
        # 峰值：持仓期内盘中最高价的最大值（Q-32 拍板取盘中最高价，不取收盘）
        peak_high_cents = max(int(b["high_cents"]) for b in held_bars)
        # 当日 = 截至 as_of 的末根 K 线，回撤用它的收盘价判定
        today_close_cents = int(held_bars[-1]["close_cents"])
        # 回撤：当日收盘 <= 峰值盘中最高价 × 0.97（交叉相乘，含等号）
        if today_close_cents * 100 > peak_high_cents * 97:
            return None
        return ExitDecision(
            code=holding.code,
            source=SOURCE_TRAILING_TAKE_PROFIT,
            op_type=OP_TYPE_TAKE_PROFIT,
            price_cents=None,
            exec_date=as_of_text,
            deferred=True,
            reason=(
                f"移动止盈：峰值 {peak_high_cents} 分，"
                f"当日收盘 {today_close_cents} 分，回撤达 3%"
            ),
            close_reason=None,
        )
