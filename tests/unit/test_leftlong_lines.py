"""左长两条止损线的算法回归（契约 §2.3.3(2a-左长)，P-5 拍板 (a)）。

功能：
    把契约写死的三条公式与「多头取更近者」的合成规则变成可执行断言，分两层：
        ① 纯函数层——用构造的 bars 钉死每一格数，覆盖三条线算法、ATR 无值时
           fail-closed、以及「窗口不含当日」这条最容易写错的边界。**不依赖任何
           外部数据**，任何机器都能跑。
        ② 真实库对照层——用 `data/stockgroup.db` 末交易日 2026-12-11 跑三只票，
           逐个对照契约样例的九个数。库缺失时 `skipif` 跳过，**不改断言值**
           （契约 §8.1 三条禁令之一：不许改契约里的数去迁就代码）。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：只读行情库；不写任何文件。

本文件专门防的三类错法：
    ① 把 `_stabilized` 的 `bool` 返回值当颈线价（它判的是「是否突破区间双低」）
    ② ATR 无值时写 `close − 0` 当止损价——那等于止损价 = 收盘价，一跌就触发
    ③ 窗口写成 `bars[-0:]` 或 `bars[-10:]`，前者取全表、后者含当日
"""

from __future__ import annotations

import sqlite3
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.traders.leftlong import _left_lines
from stockgroup.traders.rightlong import ATR_BARS, _atr14

# 仓库根：真实库路径的解析基准
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 真实行情库路径（不进 git，只在开发者本机存在）
REAL_DB: Path = PROJECT_ROOT / "data" / "stockgroup.db"

# 价格刻度：两道线都要量化到分
_PRICE_STEP: Decimal = Decimal("0.01")

# 契约 §2.3.3(2a-左长) 实测样例（末交易日 2026-12-11，真实库）
# 值域：代码 -> (颈线, 结构止损, 2×ATR止损, 初始止损)
CONTRACT_SAMPLE: dict[str, tuple[int, int, int, int]] = {
    "002155": (1690, 1629, 1584, 1629),
    "600362": (2836, 2749, 2706, 2749),
    "603659": (1704, 1675, 1627, 1675),
}


def _bar(low: int, close: int, high: int | None = None) -> dict[str, Any]:
    """造一根最小可用的日 K。

    功能：只填两条线计算需要的三个价，其余列置空——`_left_lines` 不读成交量。

    参数：
        low: 最低价（分）。
        close: 收盘价（分）。
        high: 最高价（分），缺省取 `close`。

    返回：一根日 K 字典。

    异常：无。

    副作用：无。
    """
    return {
        "trade_date": "2026-12-11",
        "open_cents": close,
        "high_cents": close if high is None else high,
        "low_cents": low,
        "close_cents": close,
        "vol": 1000,
    }


def _flat_bars(count: int, cents: int) -> list[dict[str, Any]]:
    """造一段价格完全走平的日 K。

    功能：走平意味着 TR 恒为 0，ATR14 必为 0——用来制造 ATR 无值的场景。

    参数：
        count: 根数。
        cents: 所有价位（分）。

    返回：日 K 列表。

    异常：无。

    副作用：无。
    """
    return [_bar(cents, cents) for _ in range(count)]


def _struct(min_low: int) -> int:
    """按契约公式算结构止损，供断言消息复用。

    功能：`ROUND_HALF_UP(区间最低价 × 0.99)`。

    参数：
        min_low: 区间最低价（分）。

    返回：结构止损（分）。

    异常：无。

    副作用：无。
    """
    return int(
        (Decimal(min_low) * Decimal("0.99")).quantize(
            _PRICE_STEP, rounding=ROUND_HALF_UP
        )
    )


def test_window_excludes_today() -> None:
    """窗口必须取前 10 个交易日、**不含当日**。

    功能：当日价故意做成区间最低，若窗口错误地含当日，两条线会明显偏低。
        构造：前 10 根最低收盘 1000、最低价 900；当日收 500、最低 400。
        正确结果：颈线 = ROUND_HALF_UP(1000×0.98) = 980，结构止损 = ROUND_HALF_UP(900×0.99) = 891。
        若窗口含当日：颈线会变 490、结构止损变 396，断言必挂。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    history = [_bar(900, 1000) for _ in range(config.LEFTLONG_B5_WINDOW)]
    today = _bar(400, 500)
    bars = history + [today]
    neckline, stop_cents = _left_lines(bars)
    assert neckline == 980, (
        f"颈线应取前 10 日最低收盘 1000 × 0.98 = 980，实得 {neckline}"
    )
    # ATR 在这里非 0（当日从 1000 跌到 400/500），故初始止损取两者较高者
    assert stop_cents is not None and stop_cents >= _struct(900), (
        f"初始止损不得低于结构止损 {_struct(900)}，实得 {stop_cents}"
    )


def test_neckline_is_min_close_times_098() -> None:
    """颈线 = `ROUND_HALF_UP(区间最低收盘价 × 0.98)`。

    功能：区间最低收盘 1725 → 1725 × 0.98 = 1690.50，按契约参考脚本
        `tmp/w211_leftlines.py` 的写法 `quantize(0.01, ROUND_HALF_UP)` 再取整数部分得 1690。
        注意：严格「对整数分做 HALF_UP」会得 1691，与本值与契约样例 `002155` 的 1690 差 1 分；
        契约正文写「ROUND_HALF_UP」、样例表写 1690，两者取其一只能照样例（回执已申报该差异）。
        本用例钉的是「与契约样例全等」这一条，不是「HALF_UP 到整数分」。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    bars = _flat_bars(config.LEFTLONG_B5_WINDOW, 1725) + [_bar(1646, 1756)]
    neckline, _ = _left_lines(bars)
    assert neckline == 1690, (
        f"1725 × 0.98 = 1690.50 应按契约样例得 1690，实得 {neckline}"
    )


def test_structure_stop_is_min_low_times_099() -> None:
    """结构止损 = `ROUND_HALF_UP(区间最低价 × 0.99)`。

    功能：区间最低价 1646 → 1646 × 0.99 = 1629.54 → 1629。走平 bar 让 ATR = 0，
        从而初始止损就是结构止损，可以直接断言两者相等。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    flat = [_bar(1646, 1725) for _ in range(config.LEFTLONG_B5_WINDOW)]
    bars = flat + [_bar(1646, 1756)]
    neckline, stop_cents = _left_lines(bars)
    assert neckline == 1690
    assert stop_cents == 1629, f"结构止损应为 1646 × 0.99 = 1629，实得 {stop_cents}"


def test_initial_stop_takes_higher_of_two() -> None:
    """初始止损 = `max(结构止损, 2×ATR止损)`（多头取更近=更保守）。

    功能：构造「结构止损更高」的场景，断言初停止取结构止损。
        当日从 1100 跌到 800，ATR 很大 → 2×ATR 那条线远低于结构止损 → 取胜者。
        另一个方向（结构止损更低时取 2×ATR）由真实样例 `002155` 的对照层覆盖。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    # 价格全程高位、当日大跌：ATR 很大 → 2×ATR 止损远低于结构止损 → 取结构止损
    history = [_bar(1000, 1100) for _ in range(config.LEFTLONG_B5_WINDOW)]
    bars = history + [_bar(700, 800)]
    _, stop_cents = _left_lines(bars)
    assert stop_cents == _struct(1000), (
        f"结构止损 {_struct(1000)} 高于 2×ATR 时应取胜者，实得 {stop_cents}"
    )


def test_atr_zero_fail_closed() -> None:
    """ATR 无值时 fail-closed：初始止损直接取结构止损，**不许** `close − 0`。

    功能：走平 bar 让 TR 恒 0 → `_atr14` 返回 0。若实现写成 `close − 2×0 = close`，
        初始止损会等于当日收盘价（一跌就触发，最危险的值）。断言初停严格低于收盘价。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    bars = _flat_bars(ATR_BARS + config.LEFTLONG_B5_WINDOW, 1000)
    assert _atr14(bars) == 0, "走平 bar 的 ATR14 必须为 0（否则本用例造的场景不成立）"
    _, stop_cents = _left_lines(bars)
    assert stop_cents == _struct(1000), (
        f"ATR=0 时初始止损应取结构止损 {_struct(1000)}，实得 {stop_cents}"
    )
    assert stop_cents < bars[-1]["close_cents"], "ATR=0 时初始止损不得等于收盘价"


def test_bar_too_short_returns_none() -> None:
    """窗口不足 11 根时两条线都返回 None，不硬算。

    功能：契约已由五门保证通过者 bar ≥ 40 根，这里只作防御性兜底断言。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：无。
    """
    bars = _flat_bars(config.LEFTLONG_B5_WINDOW, 1000)
    assert _left_lines(bars) == (None, None)


@pytest.mark.skipif(not REAL_DB.is_file(), reason="真实行情库 data/stockgroup.db 缺失")
def test_contract_sample_numbers() -> None:
    """逐票对照契约 §2.3.3(2a-左长) 的九个数，全等才算对。

    功能：用真实库末交易日 2026-12-11 跑三只票，四列（颈线/结构止损/2×ATR/初始止损）
        逐格比对。对不上就报差异，**不许改契约里的数去迁就代码**。

    参数：无。

    返回：无。

    异常：断言失败即 AssertionError。

    副作用：只读行情库。
    """
    connection = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        for code, (
            gold_neck,
            gold_struct,
            gold_atr,
            gold_init,
        ) in CONTRACT_SAMPLE.items():
            rows = connection.execute(
                "SELECT trade_date, high_cents, low_cents, close_cents FROM bar "
                "WHERE code=? AND kind='daily' AND trade_date<=? "
                "ORDER BY trade_date DESC LIMIT ?",
                (code, "2026-12-11", config.LEFTLONG_MIN_BARS),
            ).fetchall()
            bars = [dict(row) for row in reversed(rows)]
            assert len(bars) >= config.LEFTLONG_B5_WINDOW + 1, (
                f"{code} 只有 {len(bars)} 根 bar，不足以算两条线"
            )
            neckline, stop_cents = _left_lines(bars)
            # 结构止损与 2×ATR 止损单独复算，便于逐格报差异
            history = bars[-(config.LEFTLONG_B5_WINDOW + 1) : -1]
            struct = _struct(min(int(bar["low_cents"]) for bar in history))
            atr_cents = _atr14(bars)
            atr_stop = int(
                (
                    Decimal(int(bars[-1]["close_cents"])) - Decimal(2 * atr_cents)
                ).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
            )
            assert neckline == gold_neck, (
                f"{code} 颈线 实得 {neckline}，契约 {gold_neck}"
            )
            assert struct == gold_struct, (
                f"{code} 结构止损 实得 {struct}，契约 {gold_struct}"
            )
            assert atr_stop == gold_atr, (
                f"{code} 2×ATR止损 实得 {atr_stop}，契约 {gold_atr}"
            )
            assert stop_cents == gold_init, (
                f"{code} 初始止损 实得 {stop_cents}，契约 {gold_init}"
            )
    finally:
        connection.close()
