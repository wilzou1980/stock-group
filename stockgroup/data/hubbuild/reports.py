"""与 BOT 同日份的逐列对账及目录指纹（A-02 / A-05 / A-06 的库侧实现）。

功能：
    按 `docs/架构/派生层生产设计_20261223.md` §5.1 提供三个纯函数：

    - `compare_dataset`：两份同日份 CSV 逐列比对——表头列名与列序全等、code
      集合相等、行数相等，每格能转 `Decimal` 的按数值零容差比较，不能转的按
      原字符串逐字比较；返回差异清单（空表示一致）；
    - `compare_dirs`：按数据集键定位产出目录与基线目录的同名文件，汇总成
      `[{dataset, kind, detail}]`，`kind` 取 ok/row_diff/col_diff/value_diff/missing；
    - `fingerprint_dir`：递归全部 `*.csv`/`*.json` 文件的 md5，用于跑前跑后比
      BOT 只读区未被改动（A-06）。

    CLI 入口与 live 源漂移标记留 W4 接入；本模块只做纯比较，不写任何文件。

参数：无（模块只定义函数）。
返回：无。
异常：见各函数。
副作用：只读文件。

依据：`docs/架构/派生层生产设计_20261223.md` §5.1、§5.2；§6 W1 行。
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from stockgroup.data import csvio
from stockgroup.errors import DataMissingError

# 数据集键 → (输出根下子目录, 文件名前缀)；BOT 与自产派生层同布局
DATASET_LOCATIONS: dict[str, tuple[str, str]] = {
    "universe": ("标的池", "universe"),
    "tradable_pool": ("标的池", "可交易池"),
    "price_index": ("行情索引", "price_index"),
    "snapshot": ("收盘快照", "snapshot"),
    "snapshot_etf": ("收盘快照", "snapshot_etf"),
    "valuation": ("估值", "valuation"),
    "pct_local": ("估值", "pct_local"),
    "moneyflow": ("资金流", "moneyflow"),
    "f10": ("基础资料", "f10"),
    "indicators": ("财务/indicators", "indicators"),
    "lhb": ("事件", "lhb"),
    "block": ("事件", "block"),
}

# 不按数值比较的列（代码是定长标识，按原字符串逐字比）
_NON_NUMERIC_COLUMNS: tuple[str, ...] = ("code",)

# 指纹只收这两种后缀（.meta.json 也以 .json 结尾）
_FINGERPRINT_SUFFIXES: tuple[str, ...] = (".csv", ".json")


def _is_decimal_equal(left: str, right: str) -> bool:
    """判断两格文本能否按 Decimal 零容差判等。

    功能：两边都能转 `Decimal` 时比较数值是否相等（`12.10` 与 `12.1` 判等、
        `12.1000` 与 `12.1001` 不等）；任一边转不了返回 False，交给调用方按
        原字符串比较。
    参数：
        left: 产出文件的格值。
        right: 基线文件的格值。
    返回：
        数值相等返回 True（含转不成功但原串相等的情形由调用方另行处理时返回
        False）；否则 False。
    异常：无（`InvalidOperation`/`ValueError` 已捕获）。
    副作用：无。
    """
    try:
        return Decimal(left) == Decimal(right)
    except (InvalidOperation, ValueError):
        return False


def _cells_equal(column: str, produced: str, baseline: str) -> bool:
    """按列规则判断同一列两格是否相等。

    功能：`code` 列按原字符串逐字比较；其余列先试 Decimal 零容差数值比较，
        转不了再按原字符串逐字比较。
    参数：
        column: 列名。
        produced: 产出文件的格值。
        baseline: 基线文件的格值。
    返回：
        相等返回 True，否则 False。
    异常：无。
    副作用：无。
    """
    if produced == baseline:
        return True
    if column in _NON_NUMERIC_COLUMNS:
        return False
    return _is_decimal_equal(produced, baseline)


def _code_column(columns: tuple[str, ...]) -> str:
    """取用于对齐两张表的代码列名。

    功能：优先用 `code` 列；表头里没有 `code` 时退回第一列。
    参数：
        columns: 表头列名元组。
    返回：
        代码列列名。
    异常：无。
    副作用：无。
    """
    return "code" if "code" in columns else columns[0]


def compare_dataset(produced_csv: Path, baseline_csv: Path) -> list[str]:
    """逐列比较两份同日份 CSV，返回差异清单（空表示一致）。

    功能：设计 §5.1 比较规则：①表头列名与列序逐列全等；②code 集合相等；
        ③行数相等；④每格按 `_cells_equal`（能转 Decimal 的零容差比较，否则原
        字符串）。表头不一致时仍继续比代码集合与数值，便于一次看全差异；表头
        不一致导致的列对齐差异按列名索引各自行字典取值。

    参数：
        produced_csv: 自产派生层的当日份 CSV 路径。
        baseline_csv: BOT 基线的当日份 CSV 路径。

    返回：
        差异描述字符串列表；完全一致时为空列表。

    异常：
        `ContractError`: 文件缺失、空文件或没有表头（由 `csvio` 抛出）。

    副作用：只读两份 CSV。
    """
    produced_header = csvio.read_header(produced_csv)
    baseline_header = csvio.read_header(baseline_csv)
    diffs: list[str] = []
    if produced_header != baseline_header:
        diffs.append(
            f"表头不一致：produced={list(produced_header)} baseline={list(baseline_header)}"
        )
    produced_rows = csvio.read_csv(produced_csv)
    baseline_rows = csvio.read_csv(baseline_csv)
    produced_code_col = _code_column(produced_header)
    baseline_code_col = _code_column(baseline_header)
    produced_map = {row[produced_code_col]: row for row in produced_rows}
    baseline_map = {row[baseline_code_col]: row for row in baseline_rows}
    if len(produced_rows) != len(baseline_rows):
        diffs.append(
            f"行数不一致：produced={len(produced_rows)} baseline={len(baseline_rows)}"
        )
    missing_codes = sorted(set(baseline_map) - set(produced_map))
    extra_codes = sorted(set(produced_map) - set(baseline_map))
    if missing_codes:
        diffs.append(
            f"produced 缺代码 {len(missing_codes)} 个：{','.join(missing_codes[:10])}"
        )
    if extra_codes:
        diffs.append(
            f"produced 多代码 {len(extra_codes)} 个：{','.join(extra_codes[:10])}"
        )
    shared_columns = [col for col in baseline_header if col in produced_header]
    for code in sorted(set(produced_map) & set(baseline_map)):
        produced_row = produced_map[code]
        baseline_row = baseline_map[code]
        for column in shared_columns:
            left = produced_row.get(column, "")
            right = baseline_row.get(column, "")
            if not _cells_equal(column, left, right):
                diffs.append(
                    f"code={code} 列 {column}：produced={left!r} baseline={right!r}"
                )
    return diffs


def _classify_diffs(diffs: list[str]) -> str:
    """把差异清单归类为 `compare_dirs` 的单一 `kind`。

    功能：按严重度取最高一项：表头差异→`col_diff`；缺/多代码→`missing`；
        行数差异→`row_diff`；其余→`value_diff`。
    参数：
        diffs: `compare_dataset` 返回的差异清单（非空）。
    返回：
        kind 字符串。
    异常：无。
    副作用：无。
    """
    if any(item.startswith("表头不一致") for item in diffs):
        return "col_diff"
    if any(item.startswith(("produced 缺代码", "produced 多代码")) for item in diffs):
        return "missing"
    if any(item.startswith("行数不一致") for item in diffs):
        return "row_diff"
    return "value_diff"


def compare_dirs(
    produced: Path,
    baseline: Path,
    day: date,
    datasets: tuple[str, ...],
) -> list[dict[str, object]]:
    """按数据集键逐个比较产出目录与基线目录的当日份 CSV。

    功能：设计 §5.1 签名。每个数据集返回一条记录 `{dataset, kind, detail}`；
        `kind` 取 ok/row_diff/col_diff/value_diff/missing。文件缺失记
        `missing`；找不到布局（数据集键不在 `DATASET_LOCATIONS`）也记
        `missing` 并在 detail 指明。

    参数：
        produced: 自产派生层输出根。
        baseline: 基线派生层根（BOT `data_hub`）。
        day: 目标交易日。
        datasets: 要比较的数据集键元组。

    返回：
        每条 `{"dataset": key, "kind": kind, "detail": detail}` 的列表，
        顺序与 `datasets` 一致。

    异常：无（单个数据集的读取异常已由文件存在性检查挡在前面；文件存在但
        表头损坏由 `csvio` 抛 `ContractError` 原样上抛）。

    副作用：只读文件。
    """
    compact = day.strftime("%Y%m%d")
    records: list[dict[str, object]] = []
    for key in datasets:
        location = DATASET_LOCATIONS.get(key)
        if location is None:
            records.append(
                {
                    "dataset": key,
                    "kind": "missing",
                    "detail": f"未知数据集键，无布局：{key}",
                }
            )
            continue
        subdir, prefix = location
        produced_csv = produced / subdir / f"{prefix}_{compact}.csv"
        baseline_csv = baseline / subdir / f"{prefix}_{compact}.csv"
        if not produced_csv.is_file() or not baseline_csv.is_file():
            missing_side = "produced" if not produced_csv.is_file() else "baseline"
            records.append(
                {
                    "dataset": key,
                    "kind": "missing",
                    "detail": f"{missing_side} 缺当日份 CSV：{produced_csv} / {baseline_csv}",
                }
            )
            continue
        diffs = compare_dataset(produced_csv, baseline_csv)
        if not diffs:
            baseline_header_rows = csvio.read_csv(baseline_csv)
            records.append(
                {
                    "dataset": key,
                    "kind": "ok",
                    "detail": f"rows={len(baseline_header_rows)}",
                }
            )
            continue
        records.append(
            {"dataset": key, "kind": _classify_diffs(diffs), "detail": "；".join(diffs)}
        )
    return records


def fingerprint_dir(root: Path) -> dict[str, str]:
    """递归计算目录下全部 `*.csv` 与 `*.json` 的 md5 指纹。

    功能：设计 §5.1 签名，供 A-06 在跑前跑后各取一次 BOT 目录指纹核对未被
        改动。键是相对 `root` 的 POSIX 路径（`/` 分隔），值是文件原始字节的
        md5；目录内文件枚举后按路径排序，结果字典顺序稳定。

    参数：
        root: 待取指纹的目录根。

    返回：
        `{相对路径: md5}` 字典；目录为空时返回空字典。

    异常：
        `DataMissingError`: `root` 不存在或不是目录。

    副作用：只读文件。
    """
    if not root.is_dir():
        raise DataMissingError(f"取指纹的目录不存在：{root}")
    fingerprint: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in _FINGERPRINT_SUFFIXES:
            continue
        digest = hashlib.md5(path.read_bytes()).hexdigest()
        fingerprint[path.relative_to(root).as_posix()] = digest
    return fingerprint
