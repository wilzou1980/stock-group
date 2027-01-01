"""`valuation` 数据集：pe_ttm 取财务指标、pb 取收盘快照、ps_ttm 本地派生。

功能：
    复刻 BOT `build_valuation_1204.py`（12-22 口径）：
    - `pe_ttm` 直接取财务指标表 `pe_ttm` 列（= close/eps_ttm，东财财务口径），
      负值/缺失一律留空，不写 0；
    - `pb` 取当日收盘快照的 `pb`（腾讯原值），不与 Wind 混列；
    - `ps_ttm = total_mv（亿元）/ rev_ttm（亿元）`，4 位小数，分母 ≤0 留空；
    - 财务指标表（W3 产物）缺失时，现场从东财 F10 财务分析报表派生
      `pe_ttm/eps_ttm/rev_ttm`（`fin_a`，口径同 BOT `build_financial_1204.py`），
      不把 `pe_ttm/ps_ttm` 整列留空；取数缺口原样并入 gaps；
    - `pe_pct / pb_pct / ps_pct / dv_ratio` 恒空：历史分位与股息率只有 Wind 有，
      单批 ≤6 只，全池 4,606 只不可行，故登记一条 `ALL(N)` 缺口；
    - 行序按 universe 原序；`as_of_date` 为目标日。

    依赖两处上游，均只读：
    - 财务指标表（W3 产物，只认当日份）：`<hub>/财务/indicators/indicators_<YYYYMMDD>.csv`，
      退 `<src>/indicators/indicators_<YYYYMMDD>.csv`；不跨日读 latest 副本
      （旧日 latest 会把上一交易日的 pe_ttm 串入本日，当日份缺失时走 F10 兜底）；
    - 收盘快照：本次已产出的 `<hub>/收盘快照/snapshot_<YYYYMMDD>.csv`；没有就
      现场调 `snapshot_a.load_snapshot`（同一口径，不另写一套取数）。

参数：无（模块只定义函数）。
返回：无。
异常：`DataMissingError`（`universe.csv` 缺失）、`ContractError`（列契约不符）。
    副作用：可能发起 HTTPS 请求（快照未产出、或指标表缺失时的 F10 兜底）；
        只读上游 CSV；不写任何文件。

依据：`docs/架构/派生层生产设计_20261223.md` §3.1 行 7；BOT `build_valuation_1204.py`。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import fin_a, snapshot_a, universe_a
from stockgroup.data.hubbuild.sources.numtext import decimal_text, to_decimal

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 本模块产出的列契约（11 列）
VALUATION_OUT_COLUMNS: tuple[str, ...] = contracts.VALUATION_COLUMNS

# 本数据集来源说明（写进 meta.source）
VALUATION_SOURCE: str = (
    "本地派生：pe_ttm=close/eps_ttm（东财财务指标表）、pb=腾讯收盘快照、"
    "ps_ttm=总市值/营收TTM；历史分位与股息率未取"
)

# 本数据集口径注记（写进 meta.note）
VALUATION_NOTE: str = (
    "pe_ttm 与 pb 均取上游原值、不混源；ps_ttm 单位倍（市值与营收同为亿元）；"
    "负 PE（eps_ttm<=0）留空不写 0；分位与股息率整列留空"
)

# 行级 src 文本（逐字取自 BOT，跨日比对要一致）
_ROW_SRC: str = (
    "pe_ttm=close/eps_ttm(financial); pb=snapshot.pb; ps_ttm=total_mv/rev_ttm; "
    "分位未取(Wind 单批≤6)"
)

# ps_ttm 小数位（BOT round(...,4)）
PS_DECIMALS: int = 4

# 财务指标表的子目录与文件名前缀
INDICATORS_SUBDIR: str = "财务"
INDICATORS_DIR: str = "indicators"
INDICATORS_PREFIX: str = "indicators"

# 收盘快照的子目录与文件名前缀
SNAPSHOT_SUBDIR: str = "收盘快照"
SNAPSHOT_PREFIX: str = "snapshot"


def _read_universe(src_root: Path) -> tuple[list[str], dict[str, str]]:
    """复用 universe 数据集的加载结果，返回代码序列与代码→名称。

    功能：不另写一套 universe 解析，直接调 `universe_a.load_universe`（同一契约、
        同一名称口径），保证 valuation 的 name 列与本仓 universe 表逐字一致。

    参数：
        src_root: 行情层输入根目录。

    返回：
        `(codes, names)`；codes 按 universe 表顺序。

    异常：
        `DataMissingError`: universe.csv 缺失（由 `load_universe` 抛出）。
        `ContractError`: 列契约不符。

    副作用：只读一次源 CSV。
    """
    rows, _checks, _gaps = universe_a.load_universe(src_root)
    return [row["code"] for row in rows], {row["code"]: row["name"] for row in rows}


def _indicators_path(hub_root: Path | None, src_root: Path, day: date) -> Path | None:
    """按优先级找财务指标表当日份（不读 latest 副本）。

    功能：候选顺序为 `<hub>/财务/indicators/indicators_<d>.csv`、
        `<src>/indicators/indicators_<d>.csv`；返回第一个存在的。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        src_root: 行情层输入根。
        day: 目标交易日。

    返回：
        存在的路径，或 None（两个候选都不存在）。

    异常：无。

    副作用：无（只做存在性检查）。
    """
    stamp = day.strftime("%Y%m%d")
    candidates: list[Path] = []
    if hub_root is not None:
        base = hub_root / INDICATORS_SUBDIR / INDICATORS_DIR
        candidates.append(base / f"{INDICATORS_PREFIX}_{stamp}.csv")
    base = src_root / INDICATORS_DIR
    candidates.append(base / f"{INDICATORS_PREFIX}_{stamp}.csv")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_indicators(path: Path) -> dict[str, dict[str, str]]:
    """读财务指标表，返回代码→行字典。

    参数：
        path: 指标表路径。

    返回：
        `{code: 行}`。

    异常：
        `ContractError`: 列契约不符。

    副作用：只读一次源 CSV。
    """
    rows = csvio.read_csv(path, contracts.INDICATORS_COLUMNS)
    return {row["code"]: row for row in rows}


def _load_snapshot_map(
    src_root: Path, day: date, hub_root: Path | None
) -> tuple[dict[str, dict[str, str]], str]:
    """取当日收盘快照，返回代码→行字典与来源标记。

    功能：优先读本次已产出的 `<hub>/收盘快照/snapshot_<d>.csv`；不存在时调
        `snapshot_a.load_snapshot` 现场取（同口径，不另写取数逻辑）。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。
        hub_root: 派生层输出根（可能为 None）。

    返回：
        `(snapshot_map, source)`，source 为 `built` 或 `live`。

    异常：
        `ContractError`: 已产出的快照列契约不符。

    副作用：`live` 分支发起 HTTPS 请求。
    """
    if hub_root is not None:
        path = (
            hub_root
            / SNAPSHOT_SUBDIR
            / f"{SNAPSHOT_PREFIX}_{day.strftime('%Y%m%d')}.csv"
        )
        if path.is_file():
            # 读取侧两种形态都接受（2027-01-04 前 16 列、起 18 列），未知列仍 ContractError
            rows = csvio.read_csv_any(path, contracts.SNAPSHOT_COLUMN_VARIANTS)
            return {row["code"]: row for row in rows}, "built"
    rows, _checks, _gaps = snapshot_a.load_snapshot(src_root, day)
    return {row["code"]: row for row in rows}, "live"


def _ps_ttm(snapshot_row: dict[str, str], indicator_row: dict[str, str]) -> str:
    """按「总市值 / 营收TTM」算 ps_ttm，单位倍。

    功能：市值与营收同为亿元，直接相除；任一缺失或营收 ≤0 返回空串（不写 0）。

    参数：
        snapshot_row: 收盘快照行（取 total_mv）。
        indicator_row: 财务指标行（取 rev_ttm）。

    返回：
        4 位小数文本或空串。

    异常：无。

    副作用：无。
    """
    total_mv = to_decimal(snapshot_row.get("total_mv"))
    revenue = to_decimal(indicator_row.get("rev_ttm"))
    if total_mv is None or revenue is None or revenue <= 0:
        return ""
    return decimal_text(total_mv / revenue, PS_DECIMALS)


def _build_rows(
    codes: list[str],
    names: dict[str, str],
    snapshot_map: dict[str, dict[str, str]],
    indicators: dict[str, dict[str, str]],
    day: date,
) -> list[dict[str, str]]:
    """按 universe 原序拼 valuation 行（11 列）。

    参数：
        codes: universe 代码序。
        names: 代码→名称。
        snapshot_map: 代码→收盘快照行。
        indicators: 代码→财务指标行（文件或 F10 兜底结果）。
        day: 目标交易日。

    返回：
        valuation 行列表。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    for code in codes:
        indicator_row = indicators.get(code) or {}
        snapshot_row = snapshot_map.get(code) or {}
        rows.append(
            {
                "code": code,
                "name": names.get(code, ""),
                "pe_ttm": decimal_text(indicator_row.get("pe_ttm"), PS_DECIMALS),
                "pe_pct": "",
                "pb": decimal_text(snapshot_row.get("pb"), PS_DECIMALS),
                "pb_pct": "",
                "ps_ttm": _ps_ttm(snapshot_row, indicator_row),
                "ps_pct": "",
                "dv_ratio": "",
                "as_of_date": day.isoformat(),
                "src": _ROW_SRC,
            }
        )
    return rows


def _build_checks(
    rows: list[dict[str, str]],
    snapshot_source: str,
    indicators_path: Path | None,
    indicators_source: str,
) -> dict[str, object]:
    """汇总 valuation 的 checks 统计与口径标记。

    功能：除既有统计键外增加 `indicators_source`（`file` 或 `f10`），
        供回执与检查器区分「读 W3 指标表」与「东财 F10 现场兜底」两条路径。

    参数：
        rows: 已构建的 valuation 行。
        snapshot_source: 快照来源标记（`built`/`live`）。
        indicators_path: 读到的指标表路径（兜底时为 None）。
        indicators_source: 指标来源标记。

    返回：
        checks 字典。

    异常：无。

    副作用：无。
    """
    return {
        "rows": len(rows),
        "pe_ttm_nonnull": sum(1 for row in rows if row["pe_ttm"] != ""),
        "pb_nonnull": sum(1 for row in rows if row["pb"] != ""),
        "ps_ttm_nonnull": sum(1 for row in rows if row["ps_ttm"] != ""),
        "pct_coverage": 0,
        "pct_note": "PE/PB/PS 历史分位唯 Wind 可得且单批≤6，全池不可行，整列留空",
        "snapshot_source": snapshot_source,
        "indicators_path": str(indicators_path) if indicators_path is not None else "",
        "indicators_source": indicators_source,
        "rule": "负 PE（eps_ttm<=0）留空不写 0；pb 只用快照源，不与 Wind 混列",
        "unit": "倍 / %",
    }


def load_valuation(
    src_root: Path,
    day: date,
    hub_root: Path | None = None,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 valuation 当日份（11 列）。

    功能：读 universe 定行与名称；pe_ttm 取财务指标、pb 取快照、ps_ttm 派生；
        四个分位/股息列留空并登记缺口；行序同 universe。财务指标表缺失时
        现场从东财 F10 报表派生 pe_ttm/rev_ttm（口径同 BOT，见 `fin_a`），
        取数缺口原样并入。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。
        hub_root: 派生层输出根；None 时快照走现场取数、指标表只查 `--src`。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失。
        `ContractError`: 上游列契约不符。

    副作用：指标表缺失时发起 HTTPS 请求取 F10 与（必要时）快照；不写文件。
    """
    codes, names = _read_universe(src_root)
    snapshot_map, snapshot_source = _load_snapshot_map(src_root, day, hub_root)
    indicators_path = _indicators_path(hub_root, src_root, day)
    gaps: list[dict[str, str]] = []
    if indicators_path is None:
        indicators, fin_gaps = fin_a.fetch_valuation_metrics(codes, snapshot_map, day)
        gaps.extend(fin_gaps)
        indicators_source = "f10" if indicators else "none"
    else:
        indicators = _load_indicators(indicators_path)
        indicators_source = "file"
    rows = _build_rows(codes, names, snapshot_map, indicators, day)
    gaps.append(
        {
            "code": f"ALL({len(codes)})",
            "field": "pe_pct/pb_pct/ps_pct/dv_ratio",
            "error": (
                "历史分位与股息率只有 Wind 有，单批≤6 只，全池不可行；本表留空，需哪只点名单取"
            ),
        }
    )
    checks = _build_checks(rows, snapshot_source, indicators_path, indicators_source)
    return rows, checks, gaps
