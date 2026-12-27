"""`universe` 数据集的取数与计算：行情层清单 + 当日简称重算 ST/退市标记。

功能：
    从 `--src` 读 `universe.csv`（5 列冻结清单）与 `quotes_latest.csv`（当日简称），
    产出 6 列的当日份：
    - `name` 取 `quotes_latest.csv` 的当日简称（与 BOT 口径一致：`万  科Ａ`）；
    - `st` = 当日简称含 `ST`（忽略大小写）记 `"1"`，否则 `"0"`；
    - `delist_phase` = 当日简称去尾空白后以 `退` 结尾记 `"1"`，否则 `"0"`；
    - `market`/`board` 取 `universe.csv` 原值；
    - 行序按 `code` 升序（与 BOT 同日份一致）。
    `quotes_latest.csv` 缺某代码时沿用 `universe.csv` 的名称并在 checks 的
    `name_fallback` 里登记，同时写一条 gap（`field="name"`）。

参数：无（模块只定义函数）。
返回：无。
异常：`ContractError`（列契约不符）、`DataMissingError`（源文件缺失）。
副作用：只读 `--src` 下的两份 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 1、§4.3。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio

if TYPE_CHECKING:
    from pathlib import Path

# 本模块产出的列契约（= 派生层 universe 当日份列）
UNIVERSE_OUT_COLUMNS: tuple[str, ...] = contracts.UNIVERSE_DAILY_COLUMNS

# 本数据集来源说明（写进 meta.source）
UNIVERSE_SOURCE: str = (
    "行情层 universe.csv（标的清单）+ quotes_latest.csv（当日简称）；"
    "st/delist_phase 按当日简称重算，名称用 quotes_latest 原名（同 BOT 12-22 口径）"
)

# 本数据集口径注记（写进 meta.note）
UNIVERSE_NOTE: str = (
    "name 取 quotes_latest 当日简称（含 BOT 惯用的空格写法）；"
    "st = 简称含 ST（忽略大小写）；delist_phase = 简称以「退」结尾；"
    "market/board 沿用 universe.csv"
)


def _is_st(name: str) -> str:
    """按当日简称判 ST 标记。

    功能：
        简称含 `ST`（忽略大小写）即记 `"1"`（含 `*ST`），否则 `"0"`。
        判定对象是简称而不是 `universe.csv` 的 `st` 列——后者是冻结清单的旧值，
        BOT 12-22 实测按当日简称重算后 181→182。

    参数：
        name: 当日简称。

    返回：
        `"1"` 或 `"0"`。

    异常：无。
    副作用：无。
    """
    return "1" if "ST" in str(name).upper() else "0"


def _is_delist_phase(name: str) -> str:
    """按当日简称判退市整理期标记。

    功能：
        简称去尾空白后以 `退` 结尾记 `"1"`（如 `萃华退`、`元道退`），否则 `"0"`。

    参数：
        name: 当日简称。

    返回：
        `"1"` 或 `"0"`。

    异常：无。
    副作用：无。
    """
    return "1" if str(name).strip().endswith("退") else "0"


def load_universe(
    src_root: Path,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """从 `--src` 取数并计算 universe 当日份。

    功能：
        读 `<src>/universe.csv`（列契约 `UNIVERSE_COLUMNS`）与
        `<src>/quotes_latest.csv`（列契约 `QUOTES_LATEST_COLUMNS`），按代码升序
        产出 6 列行字典；同时产出源侧计数写入 meta.checks，以及缺口记录。

    参数：
        src_root: 行情层输入根目录（已由 build 校验非 BOT、且存在）。

    返回：
        三元组 `(rows, checks, gaps)`：
        - rows：`UNIVERSE_DAILY_COLUMNS` 列序的行字典列表；
        - checks：源侧计数字典（st_count/delist_phase_count/name_changed 等）；
        - gaps：缺口记录列表，每条 `{code, field, error}`（无缺口为空列表）。

    异常：
        `DataMissingError`: `universe.csv` 或 `quotes_latest.csv` 缺失。
        `ContractError`: 列契约不符。

    副作用：
        只读两份 CSV。
    """
    from stockgroup.errors import DataMissingError

    universe_path = src_root / "universe.csv"
    quotes_path = src_root / "quotes_latest.csv"
    if not universe_path.is_file():
        raise DataMissingError(f"--src 缺少 universe.csv：{universe_path}")
    if not quotes_path.is_file():
        raise DataMissingError(f"--src 缺少 quotes_latest.csv：{quotes_path}")

    universe_rows = csvio.read_csv(universe_path, contracts.UNIVERSE_COLUMNS)
    quote_rows = csvio.read_csv(quotes_path, contracts.QUOTES_LATEST_COLUMNS)
    quote_name = {row["code"]: row["name"] for row in quote_rows}

    result_rows: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []
    name_changed = 0
    fallback: list[str] = []
    st_count = 0
    delist_count = 0
    delist_codes: list[str] = []
    st_by_board: dict[str, int] = {}

    for item in sorted(universe_rows, key=lambda row: row["code"]):
        code = item["code"]
        frozen_name = item["name"]
        day_name = quote_name.get(code)
        if day_name is None:
            fallback.append(code)
            day_name = frozen_name
            gaps.append(
                {
                    "code": code,
                    "field": "name",
                    "error": "quotes_latest 缺该代码的当日简称，沿用 universe.csv 名称",
                }
            )
        elif day_name != frozen_name:
            name_changed += 1
        st_flag = _is_st(day_name)
        delist_flag = _is_delist_phase(day_name)
        if st_flag == "1":
            st_count += 1
            board = item["board"]
            st_by_board[board] = st_by_board.get(board, 0) + 1
        if delist_flag == "1":
            delist_count += 1
            delist_codes.append(code)
        result_rows.append(
            {
                "code": code,
                "name": day_name,
                "market": item["market"],
                "board": item["board"],
                "st": st_flag,
                "delist_phase": delist_flag,
            }
        )

    checks: dict[str, object] = {
        "universe_rows": len(result_rows),
        "st_count": st_count,
        "delist_phase_count": delist_count,
        "delist_phase_codes": sorted(delist_codes),
        "tradable_count": sum(
            1 for row in result_rows if row["st"] == "0" and row["delist_phase"] == "0"
        ),
        "pool_formula": "universe - st - delist_phase",
        "name_source": "quotes_latest.csv（当日简称）",
        "name_changed_vs_universe": name_changed,
        "name_fallback": sorted(fallback),
        "st_recomputed_from_quotes_name": True,
        "delist_phase_by_name_suffix_tui": True,
        "st_by_board": {key: st_by_board[key] for key in sorted(st_by_board)},
    }
    return result_rows, checks, gaps
