"""资金与技术判据 M1~M3、P1~P3，以及涨跌停判定。

功能：
    负责三件事：
        ① M1~M3：主口径与对照口径的 M1 同时产出（两套 M1 各自三态，互不顶替），
           M2 量比、M3 换手率；
        ② P1~P3：20 日均线、60 日均线、距 52 周最高价跌幅；
        ③ 涨跌停：只复用 `data/contracts.py` 的两个函数，四个价一律取 `snapshot()`。
    本模块**不对任何金额做单位换算**：判据只用「判符号」与「比阈值」，
    `Decimal` 直接比较原始十进制字符串即可（设计文档 §4.1）。

参数：无（本模块只定义函数与常量）。
返回：无。
异常：无（缺数据一律 False / None + 记 missing，不抛）。
副作用：无（纯函数）。

依据：`screen-contracts.md` §4.2（M1~M3）、§4.3（P1~P3）、§六（涨跌停）；
      `docs/架构/筛选模块设计_20261210.md` §4.3、§4.4、§6。
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.data.contracts import board_price_limit_pct, limit_prices
from stockgroup.screener.types import M1_FULL, M1_LITE, M1_NONE, to_decimal

# M2 的量比阈值：契约 §4.2 直接写 1，`config.py` 没有对应常量，故在此定义。
# 若日后上收 config，这里要同步改成引用，否则会出现两个阈值来源
M2_VOL_RATIO_MIN: Decimal = Decimal(1)

# 52 周窗口根数：与 `data/port_impl.WINDOW_52W_BARS` 同值。
# `screener` 不 import `data.port_impl`（只认 DataPort 协议），故在此独立定义；
# 改动时两处必须同步，否则 P3 的 52 周高点会静默错位
HI52_WINDOW_BARS: int = 250

# P3 的舍入位数：契约 §4.3 取 4 位（与 `rightlong._DIST_STEP` 的 6 位不是同一口径，
# 实测两种位数在黄金两日结论零差异，按契约取 4 位）
_DIST_STEP: Decimal = Decimal("0.0001")

# 元与分的换算单位：`snapshot` 的 *_cents 是整数分，`limit_prices()` 收元字符串
_CENTS_PER_YUAN: Decimal = Decimal(100)

# m1_mode=none 的两种成因字面量：停牌 / 两源 20 日皆空（契约 §4.2 只有两支）
NONE_CAUSE_SUSPENDED: str = "suspended"
# 成因②：非停牌，但 Wind 与东财 20 日都空
NONE_CAUSE_NO_SOURCE: str = "no_source"
# mode 非 none 时成因记空串
NO_CAUSE: str = ""


def is_suspended(snap: dict[str, Any] | None) -> bool:
    """判断当日是否停牌。

    功能：
        `snapshot()` 的 `is_suspended` 是字符串 `'0'`/`'1'`，缺失或空串一律按
        **未停牌**处理——停牌是「明确标了 1」才算，不能因为字段缺失就把整只
        当成停牌丢掉（那会把取数失败伪装成正常业务状态）。

    参数：
        snap: `DataPort.snapshot()` 的返回值；`None` 表示无快照，按未停牌处理。

    返回：
        明确标记停牌时为 True。

    异常：无。
    副作用：无（纯函数）。
    """
    if snap is None:
        return False
    return str(snap.get("is_suspended") or "").strip() == "1"


def is_m1_known(m1: bool | None) -> bool:
    """M1 是否可判。

    功能：
        **全模块只此一处定义**，禁止别处重写这个判断。分档闸门与 `m1_mode`
        报数是两件事，闸门只能看判据本身有没有值。

    参数：
        m1: 主口径或对照口径的 M1 判据值（三态）。

    返回：
        非 None 时为 True。

    异常：无。
    副作用：无（纯函数）。
    """
    return m1 is not None


def resolve_m1_mode(
    snap: dict[str, Any] | None, flow: dict[str, Any] | None
) -> tuple[str, str]:
    """解出主口径 M1 的 20 日取源结果与 none 成因。

    功能：
        按契约 §4.2 的四支顺序判定（顺序即语义）：
            ① 停牌                      → none
            ② `wind_main_net_20d` 有值   → full
            ③ `main_net_20d` 有值        → lite
            ④ 其余（两源 20 日皆空）      → none

        **`m1_mode` 只由 20 日取源决定，与当日/5 日是否缺列无关**：契约 §4.2 的
        M1 行写「任一缺 → `None`（不可判）」是判据值的三态，不是 mode 的分支。
        当日或 5 日缺、但 20 日有值时，mode 仍是 `full`/`lite`，而 `_m1_main()`
        返回 `None`——两件事分开记，才不会把「数据缺口」伪装成「两源皆空」。

        成因只有两种（停牌 / 两源皆空），与契约 §二的两个计数字段一一对应；
        契约 §4.2 已明文驳回第三个成因字段（2026-12-11 裁决），故不设。

    参数：
        snap: 当日快照，可能为 `None`。
        flow: 当日资金流，可能为 `None`。

    返回：
        `(mode, cause)`：`mode` 为 `full`/`lite`/`none`；`cause` 在 `mode != none`
        时为空串，否则为 `suspended`/`no_source`。

    异常：无。
    副作用：无（纯函数）。
    """
    # 停牌：20 日该用哪一源无意义，直接归 none（成因①）
    if is_suspended(snap):
        return M1_NONE, NONE_CAUSE_SUSPENDED

    # 资金流整份缺失时两源 20 日同为「空」，落第 ④ 支，不另设成因
    # 20 日源的选择是一个三元式，只在这一处出现：Wind 优先，`is not None` 不用 `or`
    if flow is not None and to_decimal(flow.get("wind_main_net_20d")) is not None:
        return M1_FULL, NO_CAUSE
    if flow is not None and to_decimal(flow.get("main_net_20d")) is not None:
        return M1_LITE, NO_CAUSE

    # 两源 20 日皆空：兜底无源（成因②）
    return M1_NONE, NONE_CAUSE_NO_SOURCE


def _m1_main(flow: dict[str, Any], mode: str) -> bool | None:
    """按已定的 mode 算主口径 M1。

    功能：
        三列（当日、5 日、20 日）同时为正才算通过。20 日按 mode 取源：
        `full` 取 `wind_main_net_20d`、`lite` 取 `main_net_20d`。
        先判可判性再判正负——缺列返回 `None` 而不是 False。

    参数：
        flow: 当日资金流（调用方已确认非 None）。
        mode: `resolve_m1_mode()` 给出的取源结果。

    返回：
        True/False/None。

    异常：无。
    副作用：无（纯函数）。
    """
    if mode == M1_NONE:
        return None
    main_net = to_decimal(flow.get("main_net"))
    main_net_5d = to_decimal(flow.get("main_net_5d"))
    key = "wind_main_net_20d" if mode == M1_FULL else "main_net_20d"
    main_net_20d = to_decimal(flow.get(key))
    if main_net is None or main_net_5d is None or main_net_20d is None:
        return None
    return main_net > 0 and main_net_5d > 0 and main_net_20d > 0


def _m1_east(snap: dict[str, Any] | None, flow: dict[str, Any] | None) -> bool | None:
    """算对照口径 M1：20 日固定取东财 `main_net_20d`。

    功能：
        与主口径同构（三列同时为正），但**不看 Wind**。闸门是「东财 20 日非空
        且当日与 5 日非空」——照契约字面只写「东财 20 日非空」会让 12-10 的
        6 只（当日 `main_net` 全空但东财 20 日有值）被误判为可判。

    参数：
        snap: 当日快照，可能为 `None`。
        flow: 当日资金流，可能为 `None`。

    返回：
        True/False/None（None = 不可判）。

    异常：无。
    副作用：无（纯函数）。
    """
    if is_suspended(snap) or flow is None:
        return None
    main_net = to_decimal(flow.get("main_net"))
    main_net_5d = to_decimal(flow.get("main_net_5d"))
    east_20d = to_decimal(flow.get("main_net_20d"))
    if main_net is None or main_net_5d is None or east_20d is None:
        return None
    return main_net > 0 and main_net_5d > 0 and east_20d > 0


def judge_money(
    snap: dict[str, Any] | None, flow: dict[str, Any] | None
) -> tuple[tuple[bool | None, bool, bool], str, bool | None, str, tuple[str, ...]]:
    """判定一只票的 M1~M3，一次产出两套 M1。

    功能：
        M1 与 M1_east 各自三态、互不顶替：12-04 主口径可判 4,194 只、east 只能判
        555 只，差 3,639 只。两套 M1 的算式独立，不共用中间量。

        **比设计文档 §4.3 的签名多返回一个 `none_cause`**：契约 §五 自检要求
        「none 三成因之和等于 none」，而 `m1_mode` 本身反推不出成因。把成因与
        mode 放在同一次判定里产出，避免第二处重复推导（重复推导正是 12-07 起
        BOT 侧 `lite_no20src` 口径漂移的成因）。回执里作为契约/设计增补项提交。

    参数：
        snap: 当日快照，可能为 `None`。
        flow: 当日资金流，可能为 `None`。

    返回：
        `((m1_main, m2, m3), m1_mode, m1_east, none_cause, missing)`。

    异常：无。
    副作用：无（纯函数）。
    """
    missing: list[str] = []

    # 两套 M1 与 mode、成因
    mode, cause = resolve_m1_mode(snap, flow)
    m1_main = _m1_main(flow, mode) if flow is not None else None
    m1_east = _m1_east(snap, flow)

    # M1 不可判时把缺哪一类数据记进 missing，让明细能定位
    if m1_main is None:
        if cause == NONE_CAUSE_SUSPENDED:
            missing.append("is_suspended")
        elif cause == NONE_CAUSE_NO_SOURCE:
            missing.append("main_net_20d")
        else:
            # mode 已定为 full/lite，缺的是当日或 5 日那两列，逐列判出哪一个
            if flow is None or to_decimal(flow.get("main_net")) is None:
                missing.append("main_net")
            if flow is None or to_decimal(flow.get("main_net_5d")) is None:
                missing.append("main_net_5d")

    # M2：量比不低于 1
    vol_ratio = to_decimal((snap or {}).get("vol_ratio"))
    if vol_ratio is None:
        missing.append("vol_ratio")
    m2 = vol_ratio is not None and vol_ratio >= M2_VOL_RATIO_MIN

    # M3：换手率落在闭区间内
    turnover_rate = to_decimal((snap or {}).get("turnover_rate"))
    if turnover_rate is None:
        missing.append("turnover_rate")
    m3 = (
        turnover_rate is not None
        and config.M3_TURNOVER_MIN <= turnover_rate <= config.M3_TURNOVER_MAX
    )

    return (m1_main, m2, m3), mode, m1_east, cause, tuple(missing)


def ma_cents(closes: Sequence[int], window: int) -> Decimal | None:
    """算含当日的简单移动平均线（分）。

    功能：
        根数不足 `window` 时返回 `None`，**不按可得根数凑平均**——凑出来的均线
        与真实 MA 不是同一个数，会让 P1/P2 在次新股上给出错误结论。

    参数：
        closes: 升序收盘价（分），末项为当日。
        window: 均线窗口根数。

    返回：
        均线值（`Decimal` 分）；根数不足时 `None`。

    异常：无。
    副作用：无（纯函数）。
    """
    if window <= 0 or len(closes) < window:
        return None
    total = sum(closes[-window:])
    return Decimal(total) / Decimal(window)


def judge_tech(
    bars: Sequence[dict[str, Any]], hi_lo: tuple[int, int] | None = None
) -> tuple[tuple[bool, bool, bool], tuple[str, ...]]:
    """判定一只票的 P1~P3 三项技术判据。

    功能：
        P1 收盘价高于 MA20、P2 高于 MA60、P3 距 52 周最高价跌幅不超过阈值。
        `hi52` **优先从 `bars` 的 `max(high_cents)` 算**（与 `hi_lo_52w()` 实测完全
        等价，省掉一次往返）；`hi_lo` 参数保留供将来需要 `lo52` 时扩展，当前调用方
        传 `None`。

    参数：
        bars: 升序日 K 列表，末根为 `as_of` 当日或之前最近一根。
        hi_lo: 可选的 `(最高价分, 最低价分)`；为 `None` 时从 `bars` 现算 `hi52`。

    返回：
        `((p1, p2, p3), missing)`。

    异常：无。
    副作用：无（纯函数）。
    """
    missing: list[str] = []
    closes: list[int] = [int(bar["close_cents"]) for bar in bars]

    # P1：收盘价高于 20 日均线
    ma_short = ma_cents(closes, config.MA_SHORT_WINDOW)
    if ma_short is None:
        missing.append(f"bars{config.MA_SHORT_WINDOW}")
    p1 = ma_short is not None and Decimal(closes[-1]) > ma_short

    # P2：收盘价高于 60 日均线
    ma_long = ma_cents(closes, config.MA_LONG_WINDOW)
    if ma_long is None:
        missing.append(f"bars{config.MA_LONG_WINDOW}")
    p2 = ma_long is not None and Decimal(closes[-1]) > ma_long

    # P3：距 52 周最高价的跌幅不超过阈值（负数比较，越接近 0 越强势）
    hi52 = (
        hi_lo[0]
        if hi_lo is not None
        else max((int(bar["high_cents"]) for bar in bars), default=0)
    )
    if hi52 <= 0 or not closes:
        missing.append("hi52")
        p3 = False
    else:
        dist = (Decimal(closes[-1]) / Decimal(hi52) - 1).quantize(
            _DIST_STEP, rounding=ROUND_HALF_UP
        )
        p3 = dist >= config.P3_DIST_HI52_MIN

    return (p1, p2, p3), tuple(missing)


def judge_limit(
    snap: dict[str, Any] | None, board: str
) -> tuple[bool, bool, tuple[str, ...]]:
    """按交易所口径判当日涨跌停。

    功能：
        四个价**一律取 `snapshot()` 的整数分列**：`prev_close_cents` / `last_cents` /
        `high_cents` / `low_cents`。绝不用 `bars` 的 `close_cents`——bar 表是前复权，
        与 snapshot 原始价恒差一个常数（12-04 全池 21 只非零），混用会翻面：
        `002971 和远气体` 在 12-03 与 12-04 各翻一次（12-03 涨停会从 81 变 80）。

        `board` 只能从 `pool()` 的行走（`snapshot()` 没有 board 列），由调用方传入。

    参数：
        snap: 当日快照，可能为 `None`。
        board: 板块取值，用于取涨跌幅幅度。

    返回：
        `(is_limit_up, is_limit_down, missing)`。

    异常：无。
    副作用：无（纯函数）。
    """
    if snap is None:
        return False, False, ("snapshot",)

    last_cents = snap.get("last_cents")
    prev_close_cents = snap.get("prev_close_cents")
    high_cents = snap.get("high_cents")
    low_cents = snap.get("low_cents")
    if (
        last_cents is None
        or prev_close_cents is None
        or high_cents is None
        or low_cents is None
    ):
        return False, False, ("limit_prices",)

    # 用「分/100」拼元字符串入参：精确，且不引入额外一次舍入
    prev_yuan = str(Decimal(int(prev_close_cents)) / _CENTS_PER_YUAN)
    up_yuan, down_yuan = limit_prices(prev_yuan, board_price_limit_pct(board))
    # limit_prices 内部已 quantize 到 0.01，乘 100 后是精确整数
    up_cents = int((up_yuan * _CENTS_PER_YUAN).to_integral_value())
    down_cents = int((down_yuan * _CENTS_PER_YUAN).to_integral_value())

    # 涨停 = 收在最高价 且 不低于涨停价；跌停 = 收在最低价 且 不高于跌停价
    is_up = int(last_cents) == int(high_cents) and int(last_cents) >= up_cents
    is_down = int(last_cents) == int(low_cents) and int(last_cents) <= down_cents
    return is_up, is_down, ()


# 本模块对外导出的名字
__all__ = [
    "HI52_WINDOW_BARS",
    "M2_VOL_RATIO_MIN",
    "NONE_CAUSE_NO_SOURCE",
    "NONE_CAUSE_SUSPENDED",
    "judge_limit",
    "judge_money",
    "judge_tech",
    "ma_cents",
    "resolve_m1_mode",
]
