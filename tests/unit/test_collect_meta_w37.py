"""W37/W38：collect 落盘 meta.json 的契约合规测试（自造产物，不依赖外部文件）。

背景（W38 修正）：初版读 `data/collect_w36/meta.json` 与外部只读区
`D:\\AI文档\\BOT\\...\\trade_data\\meta.json`，两者都在 gitignore / 外部机器上，
clone 后必然 ERROR。现改为自己构造 `CollectStat`、走真实的
`stockgroup.data.fetch_io.write_meta_json()` 落盘，再断言产物满足 §3.4。

测的是「代码写出来的 meta 合不合契约」，不是「某次手跑结果长什么样」。
真抓数耗时（snapshot_elapsed 真值）只能靠实跑观察，本测试不负责，见
test_snapshot_elapsed_field_is_written_as_number 的注释。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from stockgroup.data.fetch_io import CollectStat, write_meta_json

_REPO_ROOT = Path(__file__).resolve().parents[2]
# 本机 pytest 的 tmp_path 落在系统临时区会被沙箱 ACL 拒，沿用 W34 的做法自建仓库内临时目录
_TMP_ROOT = _REPO_ROOT / "data" / "tmp" / "collect_meta_w37"


@pytest.fixture(scope="module")
def work_dir() -> Iterator[Path]:
    _TMP_ROOT.mkdir(parents=True, exist_ok=True)
    yield _TMP_ROOT
    if _TMP_ROOT.exists():
        shutil.rmtree(_TMP_ROOT, ignore_errors=True)


@pytest.fixture(scope="module")
def typical_stat() -> CollectStat:
    """一份正常的采集统计；数值仅作测试输入，不是任何实跑结果的抄录。"""
    return CollectStat(
        stocks=4606,
        etf=5,
        index=6,
        fail=0,
        files=4617,
        wind_got=4602,
        tencent_fallback=4,
        suspended=["002717"],
        gaps=[],
        wind_elapsed=273.3,
        snapshot_elapsed=282.8,
        batch_fail=[],
        warn="",
        first_day="2023-11-28",
        last_day="2026-12-04",
    )


def _make_meta(work_dir: Path, name: str, stat: CollectStat) -> dict:
    """走真实 write_meta_json 落盘并读回，返回解析后的 dict。"""
    target = work_dir / name
    target.mkdir(parents=True, exist_ok=True)
    write_meta_json(target, stat, 16, {"600036": "sh600036"})
    text = (target / "meta.json").read_text(encoding="utf-8")
    return json.loads(text)


def _tencent_ratio(snapshot: dict) -> float:
    """腾讯兜底占比；纯函数，不读任何外部文件。"""
    total = snapshot["wind_got"] + snapshot["tencent_fallback"]
    assert total > 0, "快照总数必须为正"
    return snapshot["tencent_fallback"] / total


def test_snapshot_elapsed_field_is_written_as_number(
    work_dir: Path, typical_stat: CollectStat
) -> None:
    """第 4 项：snapshot_elapsed 字段存在、类型是数值、非负。

    刻意不断言 >0：真值来自真实抓数耗时，造 stat 时填多少就断言多少属自说自话。
    本用例能测的是「该字段被 write_meta_json 写进产物」，即修复前的恒缺字段问题；
    耗时是否真实只能靠实跑看（W37 回执已记录实测 282.8s），测试不负责。
    """
    snap = _make_meta(work_dir, "snap", typical_stat)["snapshot"]
    assert "snapshot_elapsed" in snap, "快照耗时字段缺失"
    value = snap["snapshot_elapsed"]
    assert isinstance(value, (int, float)) and not isinstance(value, bool), (
        f"耗时必须是数值：{value!r}"
    )
    assert value >= 0, f"耗时不应为负：{value}"


def test_batch_fail_is_array_not_missing(
    work_dir: Path, typical_stat: CollectStat
) -> None:
    """第 5 项：batch_fail 字段存在且是数组，空实现为 []。"""
    snap = _make_meta(work_dir, "batch_empty", typical_stat)["snapshot"]
    assert "batch_fail" in snap, "batch_fail 字段缺失"
    assert isinstance(snap["batch_fail"], list), (
        f"batch_fail 必须是数组：{type(snap['batch_fail'])}"
    )
    assert snap["batch_fail"] == [], "全成功时应为空数组，不是 null/缺字段"


def test_batch_fail_nonempty_serialized_as_list_of_lists(
    work_dir: Path, typical_stat: CollectStat
) -> None:
    """第 5 项补充：失败批次的元组要序列化成数组，且保留序号与摘要。"""
    stat = replace(typical_stat, batch_fail=[(2, "timeout after retry")])
    snap = _make_meta(work_dir, "batch_full", stat)["snapshot"]
    batch = snap["batch_fail"]
    assert isinstance(batch, list) and len(batch) == 1
    assert isinstance(batch[0], list), f"元组应序列化为数组：{batch[0]!r}"
    assert batch[0][0] == 2 and "timeout" in batch[0][1]


def test_tencent_fallback_ratio_judgement_is_pure() -> None:
    """第 6 项：判据本身是纯数值逻辑，用常量字典喂，不读外部 meta。

    放在 unit 而非 integration 的理由：判据「兜底占比 <1%」不依赖文件、网络或
    外部只读区，纯函数即可验证，符合单元测试定义；放 integration 还要额外维护
    收集范围配置，反而脆弱。实跑数值只作为 W37 实测记录写进回执，不进仓库测试。
    """
    healthy = {"wind_got": 4602, "tencent_fallback": 4}
    degraded = {"wind_got": 4152, "tencent_fallback": 454}
    assert _tencent_ratio(healthy) < 0.01, "0.1% 量级的健康形态必须判通过"
    assert _tencent_ratio(degraded) >= 0.01, (
        "W35 的 9.9% 退化形态必须被判据拒绝（证明判据有失败能力）"
    )


def test_meta_exposes_required_contract_fields(
    work_dir: Path, typical_stat: CollectStat
) -> None:
    """第 7 项：§3.4 必备字段齐全；as_of 取 last_day 而非命令行日期。

    elapsed_sec 不在 §3.4 必备表（仅出现于实测样本全文），故其有无都不影响合规，
    裁定结论写进回执，不在用例里钉死存在性，避免将来补字段造成假回归。
    """
    meta = _make_meta(work_dir, "required", typical_stat)
    for key in ("as_of", "generated_at", "stocks", "source"):
        assert key in meta, f"§3.4 必备字段缺失：{key}"
    assert "gaps" in meta.get("snapshot", {}), "§3.4 必备字段 snapshot.gaps 缺失"
    assert meta["as_of"] == typical_stat.last_day, (
        "as_of 应如实反映落盘截面（last_day）"
    )
