"""W121 B 段：选股漏斗分层计数（funnel）的计数口径与落盘接线。

功能：
    钉住三件事：
    ① 六层严格串联，每层 `in` 等于上一层 `out`，`Σdropped = 全池 − A`；
    ② 第 3~6 层 `reasons` 互斥（和恒等于该层 `dropped`），第 2 层 F 四条可重叠；
    ③ `cmd_screen` 把 `funnel` 写进 `screen_<d>.json`，既有七个键取值一字不动。

设计：
    造数照抄 `tests/unit/test_screener_screen.py` 的 `_judgement` / `_result` 写法，
    只覆盖与漏斗相关的判据字段；集成用例把取数口与筛选函数换成替身，
    产物目录改到 `tmp_path`，不碰真实 `data/outputs/`。
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.cli import commands
from stockgroup.screener.tier import funnel_stages
from stockgroup.screener.types import (
    M1_FULL,
    M1_LITE,
    M1_NONE,
    ScreenResult,
    StockJudgement,
    TierCount,
)

# 集成用例的筛选日（与 JSON 文件名 <d> 一致）
AS_OF: date = date(2026, 12, 19)
# 紧凑日期，产物目录名
AS_OF_COMPACT: str = "20261219"


def _judgement(**overrides: object) -> StockJudgement:
    """造一只十判据全过的票（默认 A 档），用例只改关心的字段。

    功能：
        默认值取 A 档成立的那一组，减少每个用例的重复字段。

    参数：
        overrides: 要覆盖的字段名与值。

    返回：
        `StockJudgement` 实例。

    异常：
        TypeError: 给了不存在的字段名。

    副作用：无（纯构造）。
    """
    payload: dict[str, object] = {
        "code": "600000",
        "name": "测试股",
        "board": "沪主板",
        "close_cents": 1000,
        "f1": True,
        "f2": True,
        "f3": True,
        "f4": True,
        "m1": True,
        "m2": True,
        "m3": True,
        "p1": True,
        "p2": True,
        "p3": True,
        "m1_mode": M1_FULL,
        "m1_east": True,
        "tier_main": "A",
        "tier_east": "A",
        "is_limit_up": False,
        "is_limit_down": False,
    }
    payload.update(overrides)
    return StockJudgement(**payload)  # type: ignore[arg-type]


def _result(*rows: StockJudgement, pool: int) -> ScreenResult:
    """按给定明细行装配 `ScreenResult`，四档计数由 rows 反查。

    功能：
        让集成用例走过真实 `to_payload`，同时保持四档合计等于 pool。

    参数：
        rows: 逐只明细。
        pool: 可交易池只数。

    返回：
        `ScreenResult` 实例。

    异常：无。
    副作用：无（纯构造）。
    """
    return ScreenResult(
        as_of=AS_OF.isoformat(),
        pool=pool,
        main=TierCount(
            tier_a=sum(1 for r in rows if r.tier_main == "A"),
            tier_b=sum(1 for r in rows if r.tier_main == "B"),
            tier_c=sum(1 for r in rows if r.tier_main == "C"),
            tier_d=sum(1 for r in rows if r.tier_main == "D"),
        ),
        east=TierCount(
            tier_a=sum(1 for r in rows if r.tier_east == "A"),
            tier_b=sum(1 for r in rows if r.tier_east == "B"),
            tier_c=sum(1 for r in rows if r.tier_east == "C"),
            tier_d=sum(1 for r in rows if r.tier_east == "D"),
        ),
        m1_mode_full=sum(1 for r in rows if r.m1_mode == M1_FULL),
        m1_mode_lite=sum(1 for r in rows if r.m1_mode == M1_LITE),
        m1_mode_none=sum(1 for r in rows if r.m1_mode == M1_NONE),
        m1_mode_none_suspended=0,
        m1_mode_none_no_source=sum(1 for r in rows if r.m1_mode == M1_NONE),
        board_other=sum(1 for r in rows if r.board == "其他"),
        rows=list(rows),
    )


def _sample_rows() -> list[StockJudgement]:
    """六只票覆盖六层全部出口：A / B×2 / C / D×2（D 分别卡 M1 与 F）。

    功能：
        每层都至少剔掉一只，且第 6 层两条落 B 成因各命中一次。

    参数：无。

    返回：
        六条明细，`tier_main` 与判据一致。

    异常：无。
    副作用：无。
    """
    return [
        _judgement(code="600001"),  # 全过 → A
        _judgement(
            code="600002", m3=False, p1=True, p2=False, p3=False, tier_main="B"
        ),  # M 过 2 项 → 落 B
        _judgement(
            code="600003", p1=False, p2=False, p3=True, tier_main="B"
        ),  # M 全过但仅 P3 → 落 B
        _judgement(
            code="600004", m3=False, p1=False, p2=False, p3=False, tier_main="C"
        ),  # M 过 2 项、P 皆不成立 → C
        _judgement(code="600005", m1=None, p1=True, tier_main="D"),  # M1 不可判 → D
        _judgement(code="600006", f1=False, tier_main="D"),  # F 不全过 → D
    ]


def test_六层串联每层入等于上层出() -> None:
    """六层的 in/out 逐层咬合：in[i+1] == out[i]，第一层 in 为全池。"""
    stages = funnel_stages(_result(*_sample_rows(), pool=6), pool_raw=8)
    assert [item["in"] for item in stages] == [8, 6, 5, 4, 4, 3]
    assert [item["out"] for item in stages] == [6, 5, 4, 4, 3, 1]
    for item in stages:
        assert item["dropped"] == item["in"] - item["out"]


def test_全部出局数与四档合计闭合() -> None:
    """两条恒等式：Σdropped = 全池 − A；可交易池 = A+B+C+D。"""
    result = _result(*_sample_rows(), pool=6)
    stages = funnel_stages(result, pool_raw=8)
    total_dropped = sum(item["dropped"] for item in stages)
    assert total_dropped == 8 - result.main.tier_a
    assert 6 == (
        result.main.tier_a
        + result.main.tier_b
        + result.main.tier_c
        + result.main.tier_d
    )


def test_第3至6层reasons互斥而第2层可重叠() -> None:
    """第 3 层起 reasons 之和恒等于 dropped；F 四条各自计数、可重叠。"""
    stages = funnel_stages(_result(*_sample_rows(), pool=6), pool_raw=8)
    for index in (2, 3, 4, 5):
        item = stages[index]
        assert sum(item["reasons"].values()) == item["dropped"], item["stage"]
    # 第 2 层只剔掉 600006 一只（F1 未过）
    assert stages[1]["reasons"]["F1 扣非净利润为正 未过"] == 1

    # 一只票同时不过 F1 与 F2：两条各记 1，和 2 ≥ dropped 1，不得互斥归并
    overlap = _judgement(code="600007", f1=False, f2=False, tier_main="D")
    stages2 = funnel_stages(_result(overlap, pool=1), pool_raw=1)
    assert stages2[1]["dropped"] == 1
    assert stages2[1]["reasons"]["F1 扣非净利润为正 未过"] == 1
    assert stages2[1]["reasons"]["F2 单季扣非与同比为正 未过"] == 1


def test_落B两条互斥成因各命中一次() -> None:
    """第 6 层：M 只过 2 项 1 只、仅 P3 1 只，两条之和等于 dropped 2。"""
    stages = funnel_stages(_result(*_sample_rows(), pool=6), pool_raw=8)
    last = stages[-1]
    assert last["dropped"] == 2
    assert last["reasons"] == {
        "落 B：M 只过 2 项": 1,
        "落 B：M 全过 3 项但 P1/P2 皆不成立（仅 P3）": 1,
    }


class _FakePort:
    """取数口替身：`pool()` 返回八只票（含 ST 与退市整理各一只）。"""

    def __init__(self, db_path: Path) -> None:
        """记下库路径（本替身不读库）。"""
        self.db_path = db_path

    def pool(self, day_text: str) -> list[dict[str, str]]:
        """返回全池八只：六只可交易 + 两只不可交易。"""
        assert day_text == AS_OF.isoformat()
        return [{"code": f"60000{index}", "tradable": "1"} for index in range(8)]

    def close(self) -> None:
        """替身无连接可关。"""


def test_cmd_screen写funnel且既有键不动(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """screen_<d>.json 新增 funnel 六层；as_of/pool/main 等七个键与 to_payload 全等。"""
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    hub = tmp_path / "hub"
    hub.mkdir()
    db_path = tmp_path / "x.db"
    db_path.write_bytes(b"")
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(config, "DATA_HUB_DIR", hub)

    rows = _sample_rows()
    result = _result(*rows, pool=6)
    monkeypatch.setattr(commands, "HubDataPort", _FakePort)
    monkeypatch.setattr(commands, "screen", lambda as_of, port: result)
    args = argparse.Namespace(
        as_of=AS_OF, db=str(db_path), json_output=True, detail_csv=None
    )
    assert commands.cmd_screen(args) == 0

    path = outputs / AS_OF_COMPACT / f"screen_{AS_OF_COMPACT}.json"
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    expected = commands.to_payload(result)
    for key in ("as_of", "pool", "main", "east", "m1_mode", "board_other"):
        assert payload[key] == expected[key], key
    assert len(payload["funnel"]) == 6
    assert payload["funnel"][0] == {
        "stage": "全池（含 ST 与退市整理）→ 可交易池",
        "in": 8,
        "out": 6,
        "dropped": 2,
        "reasons": {"tradable ≠ 1": 2},
    }
