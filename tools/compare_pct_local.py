"""对拍 `pct_local` 新旧两份产物：逐只比较 pe_ttm / pe_pct_5y / pe_n / pe_reliable。

功能：
    `pct_local` 从「逐只请求」切到「本地 PE 库」后，口径必须一字不差。本脚本读
    golden（改造前实跑产物）与待验产物，按 `code` 逐只比较四个数值列；缺行也算
    差异，但可用 `--gaps` 把「当日批量缺该只行」的票从差异里剔除并单列（设计
    §四.1 允许的唯一差异，且必须被 gap 点名）。

用法：
    python tools/compare_pct_local.py --golden <旧.csv> --new <新.csv> \
        [--gaps <该日 gaps_<day>.json>]

退出码：0 = 无差异（或差异全在点名缺口内）；1 = 有差异；2 = 输入缺失。
"""

from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# 必须逐只相等的数值列
COMPARE_COLUMNS: tuple[str, ...] = ("pe_ttm", "pe_pct_5y", "pe_n", "pe_reliable")


def read_rows(path: Path) -> dict[str, dict[str, str]]:
    """读 CSV 成 `{code: 行}`。

    参数：
        path: CSV 路径（UTF-8，首行表头，`code` 列存在）。

    返回：
        行字典；重复 code 后者覆盖前者。

    异常：
        `OSError`: 文件读不到。
        `KeyError`: 缺 `code` 列。

    副作用：只读文件。
    """
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows: dict[str, dict[str, str]] = {}
        for row in reader:
            rows[str(row["code"])] = {key: (value or "") for key, value in row.items()}
        return rows


def read_gap_codes(path: Path | None) -> set[str]:
    """从 gaps 文件取出「当日批量缺该只行」的代码集合。

    参数：
        path: gaps JSON 路径（顶层对象或列表，元素 `{code, field, error}`）；None 表示不剔除。

    返回：
        被点名「当日批量缺该只行」的代码集合。

    异常：
        `OSError` / `ValueError`: 文件读不到或不是合法 JSON。

    副作用：只读文件。
    """
    if path is None:
        return set()
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("gaps") if isinstance(payload, dict) else payload
    codes: set[str] = set()
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "")
            error = str(item.get("error") or "")
            if len(code) == 6 and "当日批量缺该只行" in error:
                codes.add(code)
    return codes


def compare(
    golden: dict[str, dict[str, str]],
    new: dict[str, dict[str, str]],
    tolerated: set[str],
) -> tuple[int, list[dict[str, str]], list[str], list[str], list[str]]:
    """逐只比较四列，返回（比对只数、差异明细、仅缺于新、仅缺于旧）。

    参数：
        golden: 旧产物行。
        new: 新产物行。
        tolerated: 允许差异（被 gap 点名的当日缺行票）。

    返回：
        `(compared, diffs, missing_in_new, missing_in_old, golden_failed)`；
        diffs 每项 `{code, field, golden, new}`；golden_failed 为旧产物自身
        `src="取数失败"` 的代码（旧产线联网失败留空，不算口径差异）。

    异常：无。

    副作用：无。
    """
    diffs: list[dict[str, str]] = []
    missing_in_new: list[str] = []
    missing_in_old: list[str] = []
    golden_failed: list[str] = []
    compared = 0
    for code, old_row in golden.items():
        new_row = new.get(code)
        if new_row is None:
            if code not in tolerated:
                missing_in_new.append(code)
            continue
        compared += 1
        if code in tolerated:
            continue
        if old_row.get("src") == "取数失败":
            golden_failed.append(code)
            continue
        for column in COMPARE_COLUMNS:
            old_value = old_row.get(column, "")
            new_value = new_row.get(column, "")
            if old_value != new_value:
                diffs.append(
                    {
                        "code": code,
                        "field": column,
                        "golden": old_value,
                        "new": new_value,
                    }
                )
    for code in new:
        if code not in golden:
            missing_in_old.append(code)
    return compared, diffs, missing_in_new, missing_in_old, golden_failed


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。

    参数：无。

    返回：
        `argparse.ArgumentParser`。

    异常：无。

    副作用：无。
    """
    parser = argparse.ArgumentParser(
        prog="python tools/compare_pct_local.py",
        description="pct_local 新旧产物逐只对拍（pe_ttm / pe_pct_5y / pe_n / pe_reliable）",
    )
    parser.add_argument("--golden", required=True, help="旧产物 CSV")
    parser.add_argument("--new", required=True, help="待验产物 CSV")
    parser.add_argument(
        "--gaps", default=None, help="该日 gaps JSON（剔除被点名的当日缺行票）"
    )
    parser.add_argument(
        "--examples", type=int, default=3, help="打印前几例差异（缺省 3）"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口。

    参数：
        argv: 参数列表，缺省取 `sys.argv[1:]`。

    返回：
        0 = 无差异；1 = 有差异；2 = 输入缺失。

    异常：无（输入缺失折算退出码 2）。

    副作用：只读文件、打印报告。
    """
    args = _build_parser().parse_args(argv)
    golden_path = Path(args.golden)
    new_path = Path(args.new)
    for path in (golden_path, new_path):
        if not path.is_file():
            print(f"[missing] {path}")
            return 2
    tolerated = read_gap_codes(Path(args.gaps) if args.gaps else None)
    golden = read_rows(golden_path)
    new = read_rows(new_path)
    compared, diffs, missing_in_new, missing_in_old, golden_failed = compare(
        golden, new, tolerated
    )
    print(
        f"比对 {compared} 只 / diff {len(diffs)} 只 / 缺于新 {len(missing_in_new)} 只 / 缺于旧 {len(missing_in_old)} 只"
    )
    if golden_failed:
        print(
            f"旧产物自身取数失败 {len(golden_failed)} 只（src=取数失败，不算口径差异）：{','.join(golden_failed)}"
        )
    if tolerated:
        print(f"缺口点名剔除 {len(tolerated)} 只（当日批量缺该只行）")
    for item in diffs[: max(0, args.examples)]:
        print(
            f"  - {item['code']} {item['field']}: golden={item['golden']!r} new={item['new']!r}"
        )
    for code in missing_in_new[: max(0, args.examples)]:
        print(f"  - {code}: 仅旧产物有")
    for code in missing_in_old[: max(0, args.examples)]:
        print(f"  - {code}: 仅新产物有")
    ok = not diffs and not missing_in_new and not missing_in_old
    print("结论：逐只相等" if ok else "结论：存在差异")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
