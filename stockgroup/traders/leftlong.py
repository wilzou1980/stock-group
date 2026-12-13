"""左侧长期持有交易员：估值分位 + 大幅回撤 + 缩量 + 止跌确认。

功能：
    按 `trader-contracts.md` §三（`LeftLongTrader`）实现五门，全部通过才算左侧候选：
    ①估值：PE/PB/PS 三套 5 年分位取最小值 ≤ 15%；
    ②回撤：`drop = close / top_close − 1 <= −0.30`（相对历史最高收盘价）；
    ③时间：距最高收盘日至少 90 个自然日（避免刚见顶就抄）；
    ④缩量：两套口径**双通过**（峰前 20 日均量比、峰前后各 10 日均量比），
       均要求 ≥ 0.40；换手率用 `vol × 100 / (流通股 × 1e4) × 100` 口径；
    ⑤止跌：前 10 个交易日（不含当日）收盘最小值与最低价最小值双双被当日突破。
    **Q-06 已拍板：不得实现 60 日时间止损**，`should_exit` 里不许出现等价写法；
    只保留手册 8.4 的 12 个月亏损减半 / 15 个月清仓两档（本批未接入手册档位，
    因此 `should_exit` 返回 None，等 `report` 层按手册判定）。

参数：无。
返回：无。
异常：无（个股数据缺失静默跳过）。
副作用：无（只读 DataPort，不写库）。

依据：`trader-contracts.md` §三 ②、`spec.md` FR-031~FR-045、拍板记录 Q-06/Q-16。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.models import Holding
from stockgroup.traders.base import Candidate, DataPort, ExitDecision, TraderBase
from stockgroup.traders.rightlong import _atr14

# ATR14 复用右长的实现（契约 §2.3.3(2a-左长) 已实测无循环导入）：
# `rightlong.py` 只依赖 base/config/account.models，不反向 import 本模块

# 距离刻度：回撤与缩量比都保留 4 位小数，与契约阈值比较
_RATIO_STEP: Decimal = Decimal("0.0001")

# 价格刻度：分→元的两位小数，两条止损线都要量化到分
_PRICE_STEP: Decimal = Decimal("0.01")

# 换手率口径里的百分比换算：成交量单位是手，1 手 = 100 股
_SHARES_PER_LOT: Decimal = Decimal(100)

# 流通股市值的单位换算：float_mv 单位是万元，× 1e4 得到元
_WAN_TO_YUAN: Decimal = Decimal(10000)

# 颈线折扣：颈线 = 建仓区最低收盘价 −2%（手册 `左侧A级交易策略手册（重建）.md:104`）
_NECKLINE_RATIO: Decimal = Decimal("0.98")

# 结构止损折扣：结构止损 = 区间最低价 −1%（手册 `:38`、`:149`）
_STRUCTURE_RATIO: Decimal = Decimal("0.99")


def _min_valuation_pct(valuation: dict[str, Any] | None) -> Decimal | None:
    """取 PE/PB/PS 三套 5 年分位里的最小值。

    功能：
        契约①要求三套分位取最小 ≤ 15%，任一套缺失就跳过该套而不是当 0
        （当 0 会让缺失数据的票假通过，`csv-contracts.md` 明令禁止 fillna(0)）。

    参数：
        valuation: 估值字典，含 pe_pct_5y / pb_pct_5y / ps_pct_5y。

    返回：三套里的最小值；三套全缺失返回 None。

    异常：无（无法解析的项按缺失处理）。

    副作用：无。
    """
    if not valuation:
        return None
    values: list[Decimal] = []
    for key in ("pe_pct_5y", "pb_pct_5y", "ps_pct_5y"):
        raw = valuation.get(key)
        if raw is None or raw == "":
            continue
        try:
            values.append(Decimal(str(raw)))
        except (ArithmeticError, ValueError):
            continue
    if not values:
        return None
    return min(values)


def _drop_from_top(bars: list[dict[str, Any]]) -> Decimal | None:
    """算当日收盘相对历史最高收盘价的回撤幅度。

    功能：`drop = close / top_close − 1`；契约②要求 ≤ −0.30。

    参数：
        bars: 日 K 升序列表，末根为当日。

    返回：回撤幅度（负数，保留 4 位）；无数据返回 None。

    异常：无。

    副作用：无。
    """
    if not bars:
        return None
    top_close = max(int(bar["close_cents"]) for bar in bars)
    if top_close <= 0:
        return None
    last_close = int(bars[-1]["close_cents"])
    return (Decimal(last_close) / Decimal(top_close) - 1).quantize(
        _RATIO_STEP, rounding=ROUND_HALF_UP
    )


def _days_since_top(bars: list[dict[str, Any]]) -> int:
    """算距最高收盘日的自然日数。

    功能：契约③要求至少 90 个自然日，用 `date.fromisoformat` 做真实日历差。

    参数：
        bars: 日 K 升序列表，每项含 trade_date。

    返回：自然日数；无数据返回 0。

    异常：无（日期解析失败按 0 处理）。

    副作用：无。
    """
    if not bars:
        return 0
    top_index = 0
    top_close = -1
    for index, bar in enumerate(bars):
        close = int(bar["close_cents"])
        if close > top_close:
            top_close = close
            top_index = index
    try:
        top_day = date.fromisoformat(str(bars[top_index]["trade_date"]))
        last_day = date.fromisoformat(str(bars[-1]["trade_date"]))
    except ValueError:
        return 0
    return (last_day - top_day).days


def _turnover_rate_pct(vol: int, float_shares: Decimal) -> Decimal:
    """按契约定口径算换手率（百分点）。

    功能：
        `turnover = vol × 100 / (流通股 × 1e4) × 100`，其中 `流通股 = float_mv / last`。
        这一口径与 `csv-contracts.md` 的 snapshot.turnover_rate 不同源，属左长④专用，
        不能拿 snapshot 那一列来替代（否则峰前峰后两侧量能不可比）。

    参数：
        vol: 成交量（手）。
        float_shares: 流通股数（股），必须为正。

    返回：换手率（百分点，4 位小数）。

    异常：
        ValueError: 流通股非正时抛出。

    副作用：无。
    """
    if float_shares <= 0:
        raise ValueError(f"流通股数必须为正，收到 {float_shares}")
    return (Decimal(vol) * _SHARES_PER_LOT / float_shares * Decimal(100)).quantize(
        _RATIO_STEP, rounding=ROUND_HALF_UP
    )


def _shrink_ratio_pair(
    bars: list[dict[str, Any]],
    top_index: int,
) -> tuple[Decimal, Decimal] | None:
    """算两套缩量比（峰前 20 日 / 峰前后各 10 日）。

    功能：
        契约④要求两套**双通过**（公式见 `trader-contracts.md:657`）：
        · s4a：`1 − 当前 20 日均量 / 峰值前 20 日均量`；
        · s4b：`1 − 当前 20 日均量 / 峰值前后各 10 日均量`。
        注意是「当前 ÷ 历史」再取 1 减，**不是**「历史 ÷ 当前」——后者是契约式的
        倒数，会把放量判成缩量（当前量 = 顶部 2 倍时，倒数式给 0.5000 误判 PASS，
        契约式给 −1.0000 正确 FAIL）。
        两个比值都 ≥ 0.40 才算缩量成立（即"现在明显比见顶时安静"）。

        峰前窗口按原脚本 `ls_scan_20261203.py:77-78` 的 `i0 = max(0, top_i - 20)`
        + `/(top_i - i0)` 处理：顶部落在前 20 根内时，左边界截到 0、分母取实际
        切到的根数，而不是把整只票剔掉或硬除以 20。

        根数不够就返回 None，由调用方剔除而不是硬算。

    参数：
        bars: 日 K 升序列表，每项含 vol。
        top_index: 最高收盘价所在下标。

    返回：(s4a, s4b) 两个比值；样本不足返回 None。

    异常：无。

    副作用：无。
    """
    window = config.LEFTLONG_SHRINK_BEFORE_TOP
    if len(bars) < window * 2:
        return None
    current_bars = bars[-window:]
    current_sum = sum(int(bar["vol"]) for bar in current_bars)
    if current_sum <= 0:
        return None
    current_avg = Decimal(current_sum) / Decimal(window)
    # 峰前窗口：顶部靠前时左边界截到 0，分母用实际切到的根数（对齐 i0 = max(0, top_i-20)）
    before_start = max(0, top_index - window)
    before_bars = bars[before_start:top_index]
    if not before_bars:
        return None
    before_avg = Decimal(sum(int(bar["vol"]) for bar in before_bars)) / Decimal(len(before_bars))
    if before_avg <= 0:
        return None
    around_span = config.LEFTLONG_SHRINK_AROUND_TOP
    around_bars = bars[max(0, top_index - around_span) : top_index + around_span]
    if not around_bars:
        return None
    around_avg = Decimal(sum(int(bar["vol"]) for bar in around_bars)) / Decimal(len(around_bars))
    if around_avg <= 0:
        return None
    s4a = (Decimal(1) - current_avg / before_avg).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
    s4b = (Decimal(1) - current_avg / around_avg).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
    return s4a, s4b


def _stabilized(bars: list[dict[str, Any]]) -> bool:
    """判断是否止跌（契约⑤）。

    功能：
        取前 10 个交易日（**不含当日**）的收盘最小值与最低价最小值，
        要求当日收盘高于前者、当日最低价高于后者，即两线同时被突破。

    参数：
        bars: 日 K 升序列表，末根为当日。

    返回：True 表示止跌成立。

    异常：无。

    副作用：无。
    """
    window = config.LEFTLONG_B5_WINDOW
    if len(bars) < window + 1:
        return False
    history = bars[-(window + 1) : -1]
    today = bars[-1]
    min_close = min(int(bar["close_cents"]) for bar in history)
    min_low = min(int(bar["low_cents"]) for bar in history)
    return int(today["close_cents"]) > min_close and int(today["low_cents"]) > min_low


def _skipped_pool_item(item: dict[str, Any]) -> bool:
    """判断可交易池里的一行是否应直接跳过。

    功能：
        三种情况跳过：①缺代码；②ST 股（`st` 列为 1）；③进入退市整理期
        （`delist_phase` 非 `'0'`/空）。
        `delist_phase` 是标记列，不能直接判真值——字符串 `'0'` 在 Python 里是
        真值，直接判会把整池剔光。

    参数：
        item: 池内一行（含 code / st / delist_phase）。

    返回：True 表示该行应跳过。

    异常：无（`st` 非数字按 0 处理）。

    副作用：无。
    """
    if not str(item.get("code", "")):
        return True
    if int(item.get("st", 0) or 0) == 1:
        return True
    delist_flag = str(item.get("delist_phase", "") or "").strip()
    return delist_flag not in ("", "0")


def _left_lines(bars: list[dict[str, Any]]) -> tuple[int | None, int | None]:
    """算左长的两条线：颈线与初始止损价（契约 §2.3.3(2a-左长)，P-5 拍板 (a)）。

    功能：
        窗口取 `bars[-(LEFTLONG_B5_WINDOW+1):-1]`，即**前 10 个交易日、不含当日**，
        与 `_stabilized` 同一窗口口径（但绝不复用它的 `bool` 返回值当价格）：

        · 颈线 `neckline_cents` = `ROUND_HALF_UP(区间最低收盘价 × 0.98)`；
        · 结构止损 = `ROUND_HALF_UP(区间最低价 × 0.99)`；
        · 2×ATR 止损 = `ROUND_HALF_UP(当日收盘 − 2 × ATR14)`；
        · 初始止损 `stop_price_cents` = `max(结构止损, 2×ATR止损)`——
          多头取价高者离现价更近、触发更早，故更保守（手册 `:149`「取更近者」）。

        **ATR 无值时 fail-closed**：`_atr14` 在 bar 不足或 TR 不足 14 根时返回 0，
        此时 2×ATR 那条线不存在，初始止损直接取结构止损。
        绝不许把 `close − 0` 当止损价——那等于止损价 = 收盘价，一有下跌就触发。

    参数：
        bars: 日 K 升序列表，末根为当日。

    返回：`(颈线价, 初始止损价)`，均为分/股；窗口不足 11 根时返回 `(None, None)`。

    异常：无。

    副作用：无。
    """
    window = config.LEFTLONG_B5_WINDOW
    if len(bars) < window + 1:
        return None, None
    history = bars[-(window + 1) : -1]
    min_close = min(int(bar["close_cents"]) for bar in history)
    min_low = min(int(bar["low_cents"]) for bar in history)
    neckline = int(
        (Decimal(min_close) * _NECKLINE_RATIO).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    )
    structure = int(
        (Decimal(min_low) * _STRUCTURE_RATIO).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    )
    atr_cents = _atr14(bars)
    if atr_cents <= 0:
        return neckline, structure
    atr_stop = int(
        (
            Decimal(int(bars[-1]["close_cents"]))
            - Decimal(config.STOP_ATR_MULTIPLE) * Decimal(atr_cents)
        ).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    )
    return neckline, max(structure, atr_stop)


def _candidate_of(
    code: str,
    name: str,
    bars: list[dict[str, Any]],
    reason: str,
) -> Candidate:
    """把一只通过五门的票组装成 `Candidate`，并带上左长的两条线。

    功能：
        两条线由 `_left_lines` 算出后随候选传出；落库段只取候选里的值，
        **不得从 bar 现算**（契约 §2.3.8 红线 5）。
        七门通过者 bar 数已 ≥ 40，窗口必然够，故 `None` 只作防御性兜底。

    参数：
        code: 6 位股票代码。
        name: 股票名称。
        bars: 该票日 K 升序列表（末根为当日）。
        reason: 触发买入的判据说明。

    返回：填好 `neckline_cents` 与 `structure_cents` 的候选。

    异常：无。

    副作用：无。
    """
    neckline, stop_cents = _left_lines(bars)
    return Candidate(
        code=code,
        name=name,
        reason=reason,
        structure_cents=stop_cents,
        neckline_cents=neckline,
    )


def recheck_five_gates(
    valuation: dict[str, Any] | None,
    bars: list[dict[str, Any]],
) -> tuple[bool, str]:
    """按契约 §2.7② 条件 1 复检 L_S 五门（`b2 and b3 and b4a and b4b and b5`）。

    功能：
        左长「计划内分批」加仓前，该标的必须当日重新通过五门。本函数与
        `scan_candidates` 用的是**同一批私有公式函数**（`_min_valuation_pct`
        / `_drop_from_top` / `_days_since_top` / `_shrink_ratio_pair`
        / `_stabilized`），不另写一套判据，满足「一份逻辑只有一个实现」。
        `scan_candidates` 保留自己的过滤顺序与理由串（它还要排序与剔除 ST），
        这里只回答「过 / 不过」并给出第一处不过的门。

    参数：
        valuation: 估值字典，含 pe_pct_5y / pb_pct_5y / ps_pct_5y。
        bars: 截至当日的日 K 升序列表。

    返回：
        (是否全过, 说明)。不过时说明里点明卡在哪个门与实测值；全过时说明为 `''`。

    异常：无（数据缺失按不过处理，不放宽）。

    副作用：无。
    """
    # ①估值分位：三套取最小，≤15% 才过
    min_pct = _min_valuation_pct(valuation)
    if min_pct is None:
        return False, "门①估值分位缺失（PE/PB/PS 三套全无数据）"
    if min_pct > Decimal(str(config.LEFTLONG_PCT_LIMIT)):
        return False, f"门①估值分位 {min_pct}% 高于 {config.LEFTLONG_PCT_LIMIT}%"
    # 根数不足时后续门全部无法判定，按不过处理而不是硬算
    if len(bars) < config.LEFTLONG_SHRINK_BEFORE_TOP * 2:
        return False, f"门②日 K 仅 {len(bars)} 根，不足 {config.LEFTLONG_SHRINK_BEFORE_TOP * 2} 根"
    # ②回撤幅度：相对历史最高收盘价，≤ −30% 才过
    drop = _drop_from_top(bars)
    if drop is None or drop > Decimal(str(config.LEFTLONG_DROP_LIMIT)):
        return False, f"门②回撤 {drop} 未达 {config.LEFTLONG_DROP_LIMIT}"
    # ③距最高收盘日至少 90 个自然日
    days = _days_since_top(bars)
    if days < config.LEFTLONG_MIN_DAYS_FROM_TOP:
        return False, f"门③距顶 {days} 个自然日少于 {config.LEFTLONG_MIN_DAYS_FROM_TOP} 日"
    # ④缩量两套双通过：两个比值都 ≥ 0.40
    top_index = max(range(len(bars)), key=lambda i: int(bars[i]["close_cents"]))
    shrink = _shrink_ratio_pair(bars, top_index)
    if shrink is None:
        return False, "门④缩量窗口样本不足"
    s4a, s4b = shrink
    limit = Decimal(str(config.LEFTLONG_SHRINK_LIMIT))
    if s4a < limit or s4b < limit:
        return False, f"门④缩量比 {s4a}/{s4b} 低于 {limit}（双条件必须都过）"
    # ⑤止跌确认：前 10 个交易日（不含当日）的双低被当日突破
    if not _stabilized(bars):
        return False, "门⑤当日未同时突破前 10 日收盘低点与最低价低点"
    return True, ""


class LeftLongTrader(TraderBase):
    """左侧长期持有交易员。

    功能：
        在可交易池里找"估值低位 + 大幅回撤 + 缩量 + 止跌"的票。
        五门全部通过才进候选，按回撤深度降序（回撤越深越优先，等幅震荡的票后置）。

    参数：无。
    返回：无。
    异常：无。
    副作用：无（只读数据端口）。
    """

    # 插件标识：元类据此派生 trader_id 与 display_name；类体里不许直接写这两个名字
    _plugin_name = "leftlong"

    def scan_candidates(self, as_of: date, data: DataPort) -> list[Candidate]:
        """挑出当日左长候选。

        功能：五门依次过滤，任一不过即跳过该只；通过者按回撤深度降序返回。

        参数：
            as_of: 交易日。
            data: 只读数据端口。

        返回：候选列表，按回撤深度降序；全部不合格返回空列表。

        异常：无（个股数据缺失即跳过）。

        副作用：无（只读）。
        """
        as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
        rows: list[tuple[Decimal, Candidate]] = []
        for item in data.pool(as_of_text):
            if _skipped_pool_item(item):
                continue
            code = str(item.get("code", ""))
            name = str(item.get("name", ""))
            # ①估值分位：三套取最小，≤15% 才过
            min_pct = _min_valuation_pct(data.valuation(code, as_of_text))
            if min_pct is None or min_pct > Decimal(str(config.LEFTLONG_PCT_LIMIT)):
                continue
            # 日 K 取 250 根，对齐原脚本 `ls_scan_20261203.py:62` 的 `w = bars[-250:]`；
            # 不能复用 RIGHTLONG_MIN_BARS + 60（=190 根），那会让 250 日窗口被截短、回撤与缩量都算偏
            bars = data.bars(code, as_of_text, config.LEFTLONG_MIN_BARS)
            if len(bars) < config.LEFTLONG_SHRINK_BEFORE_TOP * 2:
                continue
            # ②回撤幅度：相对历史最高收盘价，≤ −30% 才过
            drop = _drop_from_top(bars)
            if drop is None or drop > Decimal(str(config.LEFTLONG_DROP_LIMIT)):
                continue
            # ③距最高收盘日至少 90 个自然日
            if _days_since_top(bars) < config.LEFTLONG_MIN_DAYS_FROM_TOP:
                continue
            # ④缩量两套双通过：两个比值都 ≥ 0.40
            top_index = max(range(len(bars)), key=lambda i: int(bars[i]["close_cents"]))
            shrink = _shrink_ratio_pair(bars, top_index)
            if shrink is None:
                continue
            s4a, s4b = shrink
            limit = Decimal(str(config.LEFTLONG_SHRINK_LIMIT))
            if s4a < limit or s4b < limit:
                continue
            # ⑤止跌确认：前 10 个交易日（不含当日）的双低被当日突破
            if not _stabilized(bars):
                continue
            reason = (
                f"估值分位 {min_pct}%（≤{config.LEFTLONG_PCT_LIMIT}%），回撤 {drop * Decimal(100)}%，"
                f"距顶 {_days_since_top(bars)} 个自然日，缩量比 {s4a}/{s4b}"
            )
            rows.append((drop, _candidate_of(code, name, bars, reason)))
        rows.sort(key=lambda pair: pair[0])
        return [candidate for _, candidate in rows]

    def should_exit(self, holding: Holding, as_of: date, data: DataPort) -> ExitDecision | None:
        """左长不额外离场（Q-06 拍板：不得实现 60 日时间止损）。

        功能：
            拍板记录 Q-06 明确「左长 60 日时间止损停用，以手册 8.4 为准」，
            而手册 8.4 的 12 个月亏损减半 / 15 个月清仓两档依赖持仓时长与账户状态，
            属报告层判定，不属插件逐日离场。所以本方法恒返回 None，
            **不得**出现任何"持仓满 60 日即卖"的等价写法。

        参数：
            holding: 在手持仓（本方法不使用）。
            as_of: 交易日（本方法不使用）。
            data: 只读数据端口（本方法不使用）。

        返回：恒为 None。

        异常：无。

        副作用：无。
        """
        return None
