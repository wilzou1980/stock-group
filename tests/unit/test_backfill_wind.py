"""`tools/backfill_wind_from_bot.py` 的单测（#W245）。

覆盖：①只填空值、不覆盖已有值 ②WIND 六列原值原样搬迁，灌库时按 1 万元 = 1,000,000 分
换算（用真实样例 54408.63 万元 → 54,408,630,000 分）③重复跑幂等 ④BOT 文件缺失不抛异常、
计入跳过并点名。

说明：本仓库 `tmp_path` 会落在被 ACL 拦的死路径上（历史回执记录过），故自建
`case_dir` 夹具改用 `data/tmp/` 下的随机目录。
"""

from __future__ import annotations

import csv
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup.data.money import wan_to_cents
from tools import backfill_wind_from_bot as backfill

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_backfill_wind"
DAY: str = "20261223"
HEADER: list[str] = [
    "code",
    "name",
    "flow_last_date",
    "main_net",
    "main_net_status",
    "main_net_5d",
    "main_net_5d_status",
    "main_net_20d",
    "main_net_20d_pct",
    "days_20d",
    "main_net_60d",
    "main_net_60d_pct",
    "days_60d",
    "d1_tx",
    "d5_tx",
    "wind_main_net_20d",
    "wind_main_net_20d_pct",
    "wind_days_20d",
    "wind_main_net_60d",
    "wind_main_net_60d_pct",
    "wind_days_60d",
]


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次性的临时目录（来源与目标都在里面），用完即删。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_moneyflow(path: Path, rows: list[dict[str, str]]) -> None:
    """按 hub 表头写一份 LF + UTF-8(BOM) 的资金流 CSV。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in HEADER})


def _row(code: str, **wind: str) -> dict[str, str]:
    """造一行：只有 code/name 必填，Wind 六列由调用方指定。"""
    base = {"code": code, "name": f"票{code}", "flow_last_date": "2026-12-23"}
    base.update({column: wind.get(column, "") for column in backfill.WIND_COLUMNS})
    return base


def _read_rows(path: Path) -> dict[str, dict[str, str]]:
    """读回目标 CSV，按 code 建索引。"""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return {row["code"]: dict(row) for row in reader}


def test_only_fills_empty_cells_and_keeps_existing(case_dir: Path) -> None:
    """①已有值不被覆盖，只填空格子；填充行数与每列数如实统计。"""
    src = case_dir / "src"
    dst = case_dir / "dst"
    _write_moneyflow(
        src / f"moneyflow_{DAY}.csv",
        [
            _row(
                "000001",
                wind_main_net_20d="54408.63",
                wind_main_net_20d_pct="0.228991",
                wind_days_20d="11",
            ),
            _row("600519", wind_main_net_20d="1234.56", wind_days_20d="7"),
        ],
    )
    _write_moneyflow(
        dst / f"moneyflow_{DAY}.csv",
        [
            _row("000001", wind_main_net_20d="99999.99"),  # 已有值：不得被覆盖
            _row("600519"),  # 全空：应被填
        ],
    )

    plan = backfill.plan_day(DAY, src, dst)
    assert plan.state == "to_fill", plan
    # 000001：只有 main_net_20d 已有值，pct/days 两列仍空 → 也会被填（属"填空值"）
    assert plan.filled_rows == 2, plan
    assert plan.per_column["wind_main_net_20d"] == 1, plan.per_column
    assert plan.per_column["wind_main_net_20d_pct"] == 1, plan.per_column
    assert plan.per_column["wind_days_20d"] == 2, plan.per_column
    assert plan.already_filled == 1, plan

    backfill.apply_day(plan)
    after = _read_rows(dst / f"moneyflow_{DAY}.csv")
    assert after["000001"]["wind_main_net_20d"] == "99999.99", "已有值被覆盖了"
    assert after["600519"]["wind_main_net_20d"] == "1234.56"
    assert after["600519"]["wind_days_20d"] == "7"


def test_wind_values_move_verbatim_and_ingest_scales_to_cents() -> None:
    """②本工具搬原值（万元），灌库按 1 万元 = 1,000,000 分换算（真实样例）。"""
    # 真实样例：BOT moneyflow_20261223.csv 的 000001 行
    assert wan_to_cents("54408.63") == 54408630000
    assert wan_to_cents("100658.1") == 100658100000
    # 负数（净流出）同样保持符号
    assert wan_to_cents("-7245.69") == -7245690000


def test_repeat_run_is_idempotent(case_dir: Path) -> None:
    """③重复跑：第二次填充 0 行、状态为 no_change，文件内容不再变化。"""
    src = case_dir / "src"
    dst = case_dir / "dst"
    _write_moneyflow(
        src / f"moneyflow_{DAY}.csv", [_row("000001", wind_main_net_20d="54408.63")]
    )
    _write_moneyflow(dst / f"moneyflow_{DAY}.csv", [_row("000001")])

    first = cast("dict[str, Any]", backfill.run([DAY], src, dst, apply=True))
    assert first["filled_rows"] == 1, first
    snapshot = (dst / f"moneyflow_{DAY}.csv").read_bytes()

    second = cast("dict[str, Any]", backfill.run([DAY], src, dst, apply=True))
    assert second["filled_rows"] == 0, second
    assert second["days"][0]["state"] == "no_change", second["days"][0]
    assert (dst / f"moneyflow_{DAY}.csv").read_bytes() == snapshot


def test_missing_bot_file_is_reported_not_raised(case_dir: Path) -> None:
    """④BOT 文件缺失：不抛异常，计入跳过并在报告里点名。"""
    src = case_dir / "src"
    dst = case_dir / "dst"
    _write_moneyflow(dst / f"moneyflow_{DAY}.csv", [_row("000001")])

    result = cast("dict[str, Any]", backfill.run([DAY], src, dst, apply=True))
    assert result["filled_rows"] == 0, result
    skipped = result["skipped_days"]
    assert len(skipped) == 1, result
    assert skipped[0]["day"] == DAY
    assert skipped[0]["state"] == "missing_src"
    assert "缺失" in skipped[0]["reason"]

    # 目标文件缺失同理：点名 + 跳过，不新建文件
    src_only = case_dir / "src_only"
    dst_only = case_dir / "dst_empty"
    _write_moneyflow(
        src_only / f"moneyflow_{DAY}.csv", [_row("000001", wind_days_20d="3")]
    )
    result2 = cast(
        "dict[str, Any]", backfill.run([DAY], src_only, dst_only, apply=True)
    )
    assert result2["skipped_days"][0]["state"] == "missing_dst", result2
    assert not (dst_only / f"moneyflow_{DAY}.csv").exists(), (
        "目标缺失时不得凭空新建文件"
    )


def test_cli_dry_run_does_not_write(case_dir: Path) -> None:
    """⑤CLI 缺省干跑：只报告、不改文件。"""
    src = case_dir / "src"
    dst = case_dir / "dst"
    _write_moneyflow(
        src / f"moneyflow_{DAY}.csv", [_row("000001", wind_main_net_20d="1.5")]
    )
    _write_moneyflow(dst / f"moneyflow_{DAY}.csv", [_row("000001")])
    before = (dst / f"moneyflow_{DAY}.csv").read_bytes()

    code = backfill.main(
        ["--days", DAY, "--src", str(src), "--dst", str(dst), "--json"]
    )
    assert code == 0
    assert (dst / f"moneyflow_{DAY}.csv").read_bytes() == before
