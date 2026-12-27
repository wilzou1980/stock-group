"""W4-b：`build-hub` 当日 gaps 账本的覆盖/并集语义单元测试。

功能：
    钉住 2026-12-25 开发经理的 gaps 修复口径（设计 §4.3 / §4.6②）：
    ① `--only` 子集构建不得清空当日既有 `gaps_<d>.json` 里未涉及数据集的条目，
       按 `(code, field, error)` 并集合并、`count` 现算；
    ② 覆盖全部十二键的全量构建以本次结果为准（幂等覆盖）；
    ③ 既有文件缺失按空账本起步，损坏则抛 `ContractError` 不静默清零；
    ④ `read_gaps_count` 以文件现值为准（子集构建后 SUMMARY 的 `gaps=` 不虚报）。

为什么测纯函数而不跑 `build()`：`build()` 的真跑链路要联网取数、写真实 `data/hub`，
    本用例只验账本决策，故直接测 `_finalize_gaps` 等纯函数；端到端真跑结果在
    回执里贴原文（全量 12 键 → 3 条；再 `--only snapshot` → 仍 3 条）。

依据：`stockgroup/data/hubbuild/build.py`、`stockgroup/data/hubbuild/meta.py`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录。
"""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup.data.hubbuild import build as build_entry
from stockgroup.data.hubbuild.build import (
    DATASETS,
    _finalize_gaps,
    _gaps_are_all_datasets,
    _merge_with_existing_gaps,
    _read_gaps_payload,
    read_gaps_count,
)
from stockgroup.data.hubbuild.meta import gaps_payload
from stockgroup.errors import ContractError

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hubbuild_gaps"
DAY: date = date(2026, 12, 22)
COMPACT: str = DAY.strftime("%Y%m%d")

EXISTING: list[dict[str, str]] = [
    {
        "code": "ALL(4606)",
        "field": "pe_pct/pb_pct/ps_pct/dv_ratio",
        "error": "只有 Wind 有",
    },
    {"code": "ALL(4606)", "field": "wind_main_net_20d", "error": "Wind 六列不可用"},
    {"code": "002717", "field": "zljlr/d5_net", "error": "腾讯排行榜未返回"},
]
FRESH: dict[str, str] = {"code": "000001", "field": "pb", "error": "腾讯快照缺列"}


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_gaps(path: Path, gaps: list[dict[str, str]], bare: bool = False) -> None:
    """按对象形（默认）或裸数组写一份既有 gaps 文件。"""
    payload: object = gaps if bare else gaps_payload(DAY, gaps)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def test_subset_build_merges_existing_gaps(case_dir: Path) -> None:
    """`--only` 子集：既有 3 条全部保留，本次新增并入，count 现算为 4。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    _write_gaps(gaps_path, EXISTING)

    final = _finalize_gaps(gaps_path, ["snapshot"], [FRESH])

    assert len(final) == 4
    assert final[:3] == EXISTING
    assert final[3] == FRESH
    payload = gaps_payload(DAY, final)
    assert payload["count"] == 4
    assert len(final) == 4


def test_subset_build_dedupes_same_gap(case_dir: Path) -> None:
    """子集重跑上报同一缺口：按三元组去重，条数不涨。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    _write_gaps(gaps_path, EXISTING)

    final = _finalize_gaps(gaps_path, ["snapshot"], [EXISTING[0]])

    assert len(final) == 3


def test_full_build_overwrites_gaps(case_dir: Path) -> None:
    """覆盖全部十二键的全量构建：以本次结果为准（§4.6② 幂等覆盖）。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    _write_gaps(gaps_path, EXISTING)
    assert _gaps_are_all_datasets(list(DATASETS))

    final = _finalize_gaps(gaps_path, list(DATASETS), [FRESH])

    assert final == [FRESH]


def test_default_three_keys_count_as_subset() -> None:
    """不带 `--only` 的缺省三键不算全量，只能并集。"""
    assert not _gaps_are_all_datasets(["snapshot", "universe", "price_index"])


def test_missing_gaps_file_starts_empty(case_dir: Path) -> None:
    """既有 gaps 文件不存在：子集构建按空账本起步，不报错。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"

    final = _finalize_gaps(gaps_path, ["snapshot"], [FRESH])

    assert final == [FRESH]


def test_bare_array_gaps_file_is_readable(case_dir: Path) -> None:
    """既有文件是裸数组（check 也认的旧形态）时仍能并集，不丢条目。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    _write_gaps(gaps_path, EXISTING, bare=True)

    final = _finalize_gaps(gaps_path, ["snapshot"], [FRESH])

    assert len(final) == 4
    assert final[:3] == EXISTING


def test_corrupt_gaps_file_raises(case_dir: Path) -> None:
    """既有文件 JSON 非法：抛 ContractError，不静默清零。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    gaps_path.write_text("{ not json", encoding="utf-8")

    with pytest.raises(ContractError):
        _finalize_gaps(gaps_path, ["snapshot"], [FRESH])


def test_gaps_file_without_array_raises(case_dir: Path) -> None:
    """根是对象但没有 gaps 数组：抛 ContractError。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    gaps_path.write_text('{"as_of": "2026-12-22", "count": 0}\n', encoding="utf-8")

    with pytest.raises(ContractError):
        _read_gaps_payload(gaps_path)


def test_read_gaps_count_reads_file_not_run_sum(case_dir: Path) -> None:
    """`read_gaps_count` 以文件现值为准；文件不存在返回 0。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    assert read_gaps_count(gaps_path) == 0
    _write_gaps(gaps_path, EXISTING)
    assert read_gaps_count(gaps_path) == 3


def test_merge_helper_keeps_existing_order(case_dir: Path) -> None:
    """并集顺序为「既有在前、本次补充在后」，同输入同输出。"""
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    _write_gaps(gaps_path, EXISTING[:2])

    merged = _merge_with_existing_gaps(gaps_path, EXISTING)

    assert merged == EXISTING


def test_run_build_is_still_the_entry() -> None:
    """包 `__init__` 仍导出 `build` 入口函数（防止两处命名漂移）。"""
    assert callable(build_entry)
