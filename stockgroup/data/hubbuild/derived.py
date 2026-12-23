"""本地派生数据集：`tradable_pool` 过滤规则与 `pct_local` 名次法（W2 预留）。

功能：
    本模块只放「在已取到的行上做本地计算」的纯函数，不读文件、不写文件：

    - `apply_pool_rule`：`tradable_pool` 规则——`universe − st − delist_phase`，
      即只保留 `st == "0"` 且 `delist_phase == "0"` 的行，追加 `tradable="1"`；
    - `pct_local_ranks`：`pct_local` 名次法签名（W2 才实现调用，W1 只留签名与
      docstring，被调用时抛 `NotImplementedError`）。

参数：无（模块只定义函数）。
返回：无。
异常：见各函数。
副作用：无（纯函数；不读不写文件）。

依据：`docs/架构/派生层生产设计_20261223.md` §1.1、§3.1 行 2/8。
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from stockgroup.data import contracts

if TYPE_CHECKING:
    from collections.abc import Sequence

# 本模块产出的可交易池列契约
TRADABLE_POOL_OUT_COLUMNS: tuple[str, ...] = contracts.TRADABLE_POOL_COLUMNS

# 可交易池来源说明（写进 meta.source）
TRADABLE_POOL_SOURCE: str = (
    "本地派生：当日 universe 按 st=0 且 delist_phase=0 过滤（两个标记按当日简称重算）"
)

# 可交易池口径注记（写进 meta.note）
TRADABLE_POOL_NOTE: str = (
    "st=0 且 delist_phase=0；行序与 universe 同日份一致（code 升序），tradable 列恒为 1"
)


def apply_pool_rule(
    universe_rows: Sequence[dict[str, str]],
) -> tuple[list[dict[str, str]], dict[str, object]]:
    """按 `universe − st − delist_phase` 过滤出可交易池。

    功能：
        逐行保留 `st == "0"` 且 `delist_phase == "0"` 的标的，复制 6 列并追加
        `tradable="1"`（7 列，列序 = `TRADABLE_POOL_COLUMNS`）；同时统计池内外的
        计数供 meta.checks。

    参数：
        universe_rows: 当日 universe 的 6 列行字典列表（`UNIVERSE_DAILY_COLUMNS`）。

    返回：
        二元组 `(pool_rows, checks)`：
        - pool_rows：7 列过滤后行列表，保持入参顺序；
        - checks：`universe_rows/st_count/delist_phase_count/delist_phase_codes/
          tradable_count/pool_formula/name_source`。

    异常：无（入参缺列时 `KeyError` 直接暴露，不吞）。

    副作用：无（纯函数）。
    """
    pool_rows: list[dict[str, str]] = []
    st_count = 0
    delist_count = 0
    delist_codes: list[str] = []
    for row in universe_rows:
        if row["st"] != "0":
            st_count += 1
        if row["delist_phase"] != "0":
            delist_count += 1
            delist_codes.append(row["code"])
        if row["st"] == "0" and row["delist_phase"] == "0":
            pool_rows.append(
                {
                    "code": row["code"],
                    "name": row["name"],
                    "market": row["market"],
                    "board": row["board"],
                    "st": row["st"],
                    "delist_phase": row["delist_phase"],
                    "tradable": "1",
                }
            )
    checks: dict[str, object] = {
        "universe_rows": len(universe_rows),
        "st_count": st_count,
        "delist_phase_count": delist_count,
        "delist_phase_codes": sorted(delist_codes),
        "tradable_count": len(pool_rows),
        "pool_formula": "universe - st - delist_phase",
        "name_source": "当日 universe 的 name（来自 quotes_latest 当日简称）",
    }
    return pool_rows, checks


def pct_local_ranks(
    pe_by_code: dict[str, Decimal],
    window_days: int,
) -> dict[str, tuple[Decimal, bool]]:
    """`pct_local` 名次法：按 PE_TTM 在窗口内算百分位（W2 预留签名）。

    功能：
        设计 §3.1 行 8 的口径：`pct=(rank-1)/n*100`，窗口近 5 年，只取 PE_TTM>0，
        `n<1000` 时 reliable=0。**W1 不调用本函数**（W2 才实现），保留签名与
        docstring 以免 W2 改接口。

    参数：
        pe_by_code: 代码 → 日序列 PE_TTM（仅用于 W2 实现时对齐签名）。
        window_days: 回看窗口天数。

    返回：
        W2 实现后：代码 → (百分位, 是否可靠) 的字典。

    异常：
        `NotImplementedError`: W1 阶段调用即抛出。

    副作用：无。
    """
    raise NotImplementedError("pct_local 名次法在 W2 实现（W1 仅预留签名）")
