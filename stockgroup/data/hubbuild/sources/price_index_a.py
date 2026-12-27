"""`price_index` 数据集的取数与计算：逐只日K末根汇总。

功能：
    遍历 `--src/daily/<code>.csv`（列契约 `KLINE_COLUMNS`），逐只取：
    - `rows`：数据行数（不含表头）；
    - `first_day` / `last_day`：首末行日期（源文件升序，按文件原序取）；
    - `last_close`：末行收盘价，按 `Decimal` 归一化成 BOT 口径文本
      （去尾零且至少保留 1 位小数：`11.9200`→`11.92`、`9.0000`→`9.0`、`1500.0000`→`1500.0`）；
    - `name`：取 `universe.csv` 的名称（BOT price_index 用无空格原名，非 quotes 简称）。
    行序按 `code` 升序。停牌股（末行日期早于目标日）照样入表，只在 checks 记
    `stale_last_day`（BOT 12-22 同口径：4606 行含 10 只停牌股）。

参数：无（模块只定义函数）。
返回：无。
异常：`ContractError`（列契约不符）、`DataMissingError`（universe.csv 缺失）。
副作用：只读 `--src` 下的 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 3。
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（= 派生层 price_index 当日份列）
PRICE_INDEX_OUT_COLUMNS: tuple[str, ...] = contracts.PRICE_INDEX_COLUMNS

# 本数据集来源说明（写进 meta.source）
PRICE_INDEX_SOURCE: str = "行情层 daily/*.csv 末根（前复权日K）；name 取 universe.csv，last_close 按 Decimal 归一化"

# 本数据集口径注记（写进 meta.note）
PRICE_INDEX_NOTE: str = (
    "逐只读 daily/<code>.csv 首末行与行数；停牌股取末根并计入 stale_last_day，不入 gaps"
)


def format_close(raw: str) -> str:
    """把日K收盘价文本归一化成 BOT 口径。

    功能：
        用 `Decimal`（禁 float/内置 round）去尾零，且至少保留 1 位小数：
        `'11.9200'`→`'11.92'`、`'9.0000'`→`'9.0'`、`'1500.0000'`→`'1500.0'`。
        该口径已在 12-22 源数据上对 BOT import 逐只核过 4606/4606 全等。

    参数：
        raw: 日K 的 close 原值（四位小数文本）。

    返回：
        归一化后的文本。

    异常：
        `decimal.InvalidOperation`: `raw` 不是合法数字时抛出（源数据坏行暴露，不吞）。

    副作用：无（纯函数）。
    """
    text = format(Decimal(raw).normalize(), "f")
    return text if "." in text else f"{text}.0"


def load_price_index(
    src_root: Path, day: date
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """从 `--src` 逐只日K 汇总出 price_index 当日份。

    功能：
        以 `<src>/universe.csv` 的代码集合为基准（按代码升序），逐只流式读
        `daily/<code>.csv` 取首末行与行数。日K 文件缺失或只有表头的代码记一条
        gap（`field="daily"`）并跳过该行；末行日期 ≠ 目标日的代码计入
        `stale_last_day`（不记 gap，BOT 同口径）。

    参数：
        src_root: 行情层输入根目录。
        day: 目标交易日（用来统计停牌股数）。

    返回：
        三元组 `(rows, checks, gaps)`：
        - rows：`PRICE_INDEX_COLUMNS` 列序的行字典列表；
        - checks：源侧计数字典（universe_joined/daily_missing/stale_last_day 等）；
        - gaps：缺口记录列表，每条 `{code, field, error}`。

    异常：
        `DataMissingError`: `universe.csv` 缺失。
        `ContractError`: 日K 列契约不符。

    副作用：
        只读 `--src` 下的 CSV。
    """
    from stockgroup.errors import DataMissingError

    universe_path = src_root / "universe.csv"
    if not universe_path.is_file():
        raise DataMissingError(f"--src 缺少 universe.csv：{universe_path}")
    universe_rows = csvio.read_csv(universe_path, contracts.UNIVERSE_COLUMNS)
    name_by_code = {row["code"]: row["name"] for row in universe_rows}
    codes = sorted(name_by_code)
    daily_dir = src_root / "daily"

    rows: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    stale_codes: list[str] = []
    missing_codes: list[str] = []
    total_bars = 0

    for code in codes:
        kline_path = daily_dir / f"{code}.csv"
        if not kline_path.is_file():
            missing_codes.append(code)
            gaps.append(
                {"code": code, "field": "daily", "error": f"日K文件缺失：{kline_path}"}
            )
            continue
        first_day = ""
        last_day = ""
        last_close = ""
        bar_count = 0
        for row_values in csvio.iter_rows(kline_path, csvio.KLINE_COLUMNS):
            date_text, close_text = row_values[0], row_values[4]
            if bar_count == 0:
                first_day = date_text
            last_day = date_text
            last_close = close_text
            bar_count += 1
        if bar_count == 0:
            missing_codes.append(code)
            gaps.append(
                {
                    "code": code,
                    "field": "daily",
                    "error": f"日K文件只有表头：{kline_path}",
                }
            )
            continue
        total_bars += bar_count
        if last_day != day.isoformat():
            stale_codes.append(code)
        rows.append(
            {
                "code": code,
                "name": name_by_code[code],
                "rows": str(bar_count),
                "first_day": first_day,
                "last_day": last_day,
                "last_close": format_close(last_close),
            }
        )

    checks: dict[str, object] = {
        "universe_joined": len(codes),
        "daily_missing": len(missing_codes),
        "daily_missing_codes": missing_codes,
        "bars_total": total_bars,
        "stale_last_day": len(stale_codes),
        "stale_last_day_codes": stale_codes,
    }
    return rows, checks, gaps
