"""一次性回填：把 BOT 资金流 CSV 的 Wind 六列搬进本仓库 hub 产物（#W245）。

功能：
    按 `code` 对齐，把 `D:\\AI文档\\BOT\\groups\\股票投资组\\data_hub\\资金流\\
    moneyflow_<YYYYMMDD>.csv` 里 Wind 六列的非空值，填进 `data/hub/资金流/` 下
    同名文件；**只填目标为空且来源有值的格子**，不覆盖已有值，重复运行为 0 填充。
    一次性迁移工具，不进流水线、不新增运行时依赖（只用标准库 + 本仓库 `money`）。

口径：
    六列单位与 BOT 一致（万元 / 百分比 / 天），本工具只搬原值、不做换算；万元→分
    的换算由 `ingest-hub` 的 `money.wan_to_cents`（1 万元 = 1,000,000 分）在灌库时完成，
    与 legacy 灌库路径同一实现。

用法：
    ``python tools/backfill_wind_from_bot.py --days 20261223,20261224``（只报告）
    ``python tools/backfill_wind_from_bot.py --from 20261221 --to 20261224 --apply``
    ``--json`` 输出机器可读结果；``--src`` / ``--dst`` 可改来源与目标目录。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

# 仓库根（本文件位于 <repo>/tools/ 下）
REPO_ROOT: Path = Path(__file__).resolve().parents[1]

# BOT 资金流目录（只读来源；一次性迁移，不做运行时依赖）
DEFAULT_SRC: Path = Path(r"D:\AI文档\BOT\groups\股票投资组\data_hub\资金流")

# 本仓库 hub 资金流目录（目标）
DEFAULT_DST: Path = REPO_ROOT / "data" / "hub" / "资金流"

# 本次迁移的六个 Wind 列，顺序与 hub 表头一致
WIND_COLUMNS: tuple[str, ...] = (
    "wind_main_net_20d",
    "wind_main_net_20d_pct",
    "wind_days_20d",
    "wind_main_net_60d",
    "wind_main_net_60d_pct",
    "wind_days_60d",
)

# 单位依据，写进报告供口径核对
UNIT_BASIS: str = (
    "wind_main_net_20d / wind_main_net_60d 为万元，wind_*_pct 为百分比，wind_days_* 为天数；"
    "本工具只搬原值不改单位，灌库时万元→分乘 1,000,000（money.wan_to_cents / CENTS_PER_WAN，"
    "与 legacy 灌库同一实现）"
)


@dataclass
class DayPlan:
    """单日回填计划（干跑与实跑共用同一份计算结果）。"""

    day: str
    src_path: Path
    dst_path: Path
    state: str
    reason: str = ""
    target_rows: int = 0
    filled_rows: int = 0
    per_column: dict[str, int] = field(default_factory=dict)
    already_filled: int = 0
    bot_only_codes: int = 0
    # 待写入的完整目标表（header + rows），实跑时落盘
    header: list[str] = field(default_factory=list)
    rows: list[dict[str, str]] = field(default_factory=list)
    changed: bool = False

    def as_dict(self) -> dict[str, object]:
        """转成报告用的可序列化结构。

        返回：
            单日结果字典（不含整表数据）。

        副作用：无。
        """
        return {
            "day": self.day,
            "src": str(self.src_path),
            "dst": str(self.dst_path),
            "state": self.state,
            "reason": self.reason,
            "target_rows": self.target_rows,
            "filled_rows": self.filled_rows,
            "per_column": dict(self.per_column),
            "already_filled": self.already_filled,
            "bot_only_codes": self.bot_only_codes,
        }


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """读 UTF-8(BOM) CSV，返回表头与按行字典。

    参数：
        path: CSV 路径。

    返回：
        `(header, rows)`；`rows` 每项按表头键取值，值已去首尾空白。

    异常：
        OSError: 文件读不了。

    副作用：无。
    """
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = [name.strip() for name in (reader.fieldnames or [])]
        rows: list[dict[str, str]] = []
        for raw in reader:
            rows.append(
                {
                    key: (value or "").strip()
                    for key, value in raw.items()
                    if key is not None
                }
            )
    return header, rows


def _write_csv(path: Path, header: list[str], rows: list[dict[str, str]]) -> None:
    """用 UTF-8(BOM) + LF 写回 CSV，保持与 hub 产物同一编码风格。

    参数：
        path: 目标路径。
        header: 表头顺序。
        rows: 行数据。

    返回：无。

    副作用：覆盖 `path`。
    """
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in header})


def plan_day(day: str, src_dir: Path, dst_dir: Path) -> DayPlan:
    """计算单日需要填充的格子，不改任何文件。

    参数：
        day: 八位日期，如 `20261223`。
        src_dir: BOT 资金流目录。
        dst_dir: 本仓库 hub 资金流目录。

    返回：
        `DayPlan`；`state` 为 `to_fill` / `no_change` / `missing_src` / `missing_dst`。

    异常：无（缺失文件折成 state + reason，不抛）。

    副作用：无。
    """
    src_path = src_dir / f"moneyflow_{day}.csv"
    dst_path = dst_dir / f"moneyflow_{day}.csv"
    plan = DayPlan(
        day=day,
        src_path=src_path,
        dst_path=dst_path,
        state="no_change",
        per_column={column: 0 for column in WIND_COLUMNS},
    )
    if not src_path.is_file():
        plan.state = "missing_src"
        plan.reason = "BOT 来源文件缺失，整日跳过"
        return plan
    if not dst_path.is_file():
        plan.state = "missing_dst"
        plan.reason = "目标 hub 文件缺失（该日未构建），整日跳过"
        return plan

    _src_header, src_rows = _read_csv(src_path)
    header, rows = _read_csv(dst_path)
    missing_columns = [column for column in WIND_COLUMNS if column not in header]
    if missing_columns:
        plan.state = "missing_dst"
        plan.reason = f"目标表头缺列：{','.join(missing_columns)}"
        return plan

    src_by_code = {row.get("code", ""): row for row in src_rows if row.get("code")}
    plan.header = header
    plan.rows = rows
    plan.target_rows = len(rows)
    filled_rows = 0
    for row in rows:
        code = row.get("code", "")
        source = src_by_code.get(code)
        touched = False
        if any(row.get(column, "") for column in WIND_COLUMNS):
            plan.already_filled += 1
        for column in WIND_COLUMNS:
            current = row.get(column, "")
            if current:
                continue
            value = (source or {}).get(column, "")
            if not value:
                continue
            row[column] = value
            plan.per_column[column] += 1
            touched = True
        if touched:
            filled_rows += 1
    plan.filled_rows = filled_rows
    plan.changed = filled_rows > 0
    plan.state = "to_fill" if plan.changed else "no_change"
    if not plan.changed:
        plan.reason = "目标已有值或来源无值，无需填充"
    target_codes = {row.get("code", "") for row in rows}
    plan.bot_only_codes = sum(1 for code in src_by_code if code not in target_codes)
    return plan


def apply_day(plan: DayPlan) -> None:
    """把计划里已填好的整表写回目标 CSV。

    参数：
        plan: `plan_day` 的结果。

    返回：无。

    异常：
        OSError: 写盘失败。

    副作用：覆盖目标 CSV（仅在 `plan.changed` 时）。
    """
    if not plan.changed:
        return
    _write_csv(plan.dst_path, plan.header, plan.rows)


def _parse_days(
    days: str | None, day_from: str | None, day_to: str | None
) -> list[str]:
    """把 `--days` 或 `--from/--to` 归一成八位日期列表。

    参数：
        days: 逗号分隔的八位日期，或 None。
        day_from: 起始八位日期，或 None。
        day_to: 结束八位日期，或 None。

    返回：
        去重排序后的日期列表。

    异常：
        ValueError: 既没给 `--days` 也没给完整 `--from/--to`，或日期不是八位数字。

    副作用：无。
    """
    if days:
        picked = [item.strip() for item in days.split(",") if item.strip()]
    elif day_from and day_to:
        start, end = int(day_from), int(day_to)
        picked = _calendar_iter(start, end)
    else:
        raise ValueError("必须给 --days，或同时给 --from 与 --to")
    for item in picked:
        if len(item) != 8 or not item.isdigit():
            raise ValueError(f"日期必须是八位数字：{item!r}")
    return sorted(set(picked))


def _calendar_iter(start: int, end: int) -> list[str]:
    """按自然日枚举区间内的八位日期（含端点）。

    参数：
        start: 起始 `YYYYMMDD` 整数值。
        end: 结束 `YYYYMMDD` 整数值。

    返回：
        升序八位日期列表。

    异常：
        ValueError: 起止顺序颠倒。

    副作用：无。
    """
    from datetime import date, timedelta

    if end < start:
        raise ValueError(f"--to 早于 --from：{end} < {start}")
    first = date(start // 10000, start // 100 % 100, start % 100)
    last = date(end // 10000, end // 100 % 100, end % 100)
    picked: list[str] = []
    cursor = first
    while cursor <= last:
        picked.append(cursor.strftime("%Y%m%d"))
        cursor += timedelta(days=1)
    return picked


def run(
    days: list[str], src_dir: Path, dst_dir: Path, apply: bool
) -> dict[str, object]:
    """对多日执行干跑或实跑并汇总。

    参数：
        days: 八位日期列表。
        src_dir: BOT 资金流目录。
        dst_dir: 本仓库 hub 资金流目录。
        apply: 为真时写回目标文件。

    返回：
        汇总字典（含每日明细与合计）。

    异常：
        OSError: 写盘失败（仅 apply 时）。

    副作用：
        `apply` 为真时覆盖目标 CSV。
    """
    plans = [plan_day(day, src_dir, dst_dir) for day in days]
    if apply:
        for plan in plans:
            apply_day(plan)
    return {
        "apply": apply,
        "days": [plan.as_dict() for plan in plans],
        "filled_rows": sum(plan.filled_rows for plan in plans),
        "per_column": {
            column: sum(plan.per_column.get(column, 0) for plan in plans)
            for column in WIND_COLUMNS
        },
        "skipped_days": [
            {"day": plan.day, "state": plan.state, "reason": plan.reason}
            for plan in plans
            if plan.state in {"missing_src", "missing_dst"}
        ],
        "unit_basis": UNIT_BASIS,
    }


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    参数：
        argv: 参数列表（None 时取 `sys.argv[1:]`）。

    返回：
        0 正常；1 参数非法（日期格式/范围）。

    副作用：`--apply` 时写目标 CSV；否则只打印报告。
    """
    parser = argparse.ArgumentParser(
        prog="backfill_wind_from_bot.py",
        description="把 BOT 资金流 CSV 的 Wind 六列一次性回填进本仓库 hub 产物",
    )
    parser.add_argument("--days", default=None, help="八位日期，逗号分隔")
    parser.add_argument("--from", dest="day_from", default=None, help="起始八位日期")
    parser.add_argument("--to", dest="day_to", default=None, help="结束八位日期")
    parser.add_argument("--src", default=str(DEFAULT_SRC), help="BOT 资金流目录")
    parser.add_argument("--dst", default=str(DEFAULT_DST), help="本仓库 hub 资金流目录")
    parser.add_argument(
        "--apply", action="store_true", help="写回目标文件（缺省只干跑）"
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    try:
        days = _parse_days(args.days, args.day_from, args.day_to)
    except ValueError as err:
        print(f"参数错误：{err}", file=sys.stderr)
        return 1
    result = run(days, Path(args.src), Path(args.dst), bool(args.apply))
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    filled = result["filled_rows"]
    per_column = result["per_column"]
    skipped = result["skipped_days"]
    assert isinstance(filled, int)
    assert isinstance(per_column, dict)
    assert isinstance(skipped, list)
    mode = "实跑" if result["apply"] else "干跑（未写盘）"
    print(f"回填{mode}：{len(days)} 天，填充 {filled} 行")
    for column in WIND_COLUMNS:
        print(f"  {column}: {per_column[column]}")
    for item in skipped:
        assert isinstance(item, dict)
        print(f"  跳过 {item['day']}：{item['state']} —— {item['reason']}")
    print(f"单位依据：{UNIT_BASIS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
