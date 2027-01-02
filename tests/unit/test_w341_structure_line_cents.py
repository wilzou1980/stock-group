"""W341 用例：候选新增 `structure_line_cents` 字段（需求 20270102 A-01 / A-02）。

功能：
    钉住需求 `docs/需求/需求_20270102_选股页A类清单结构线价.md` 的后端部分：
    ①A-01 `cli/trader_view.candidates_payload` 每条候选含 `structure_line_cents`，
      值逐字镜像同对象 `structure_cents`（整数分或 None），`structure_cents` 原样不变；
    ②A-02 真实 20261231 产物左长 248 条候选镜像齐全（603986 = 18812），
      右长 0 条、右交 0 条；
    ③旧产物缺该键时不抛异常、不被改写。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只读 `data/outputs/<日期>/trader_*_<日期>.json`（不写）；不碰
    `data/collect/`、`data/stockgroup.db` 与 `data/stockgroup_hub.db`。

依据：docs/需求/需求_20270102_选股页A类清单结构线价.md A-01、A-02、字段契约。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from stockgroup.cli import trader_view
from stockgroup.traders.types import Candidate

# 项目根目录：本文件位于 tests/unit 之下
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 真实产物根目录（只读）：data/outputs
OUTPUTS_DIR: Path = REPO_ROOT / "data" / "outputs"

# 需求点名的实测日期（紧凑格式）
COMPACT: str = "20261231"

# 左长产物里被点名的结构价样本：603986 兆易创新 18812 分
PICK_CODE: str = "603986"

# 该样本应镜像出的结构线价（整数分）
PICK_STRUCTURE_CENTS: int = 18812

# 左长 2026-12-31 的候选条数（需求 A-02 写死）
LEFTLONG_CANDIDATE_COUNT: int = 248


def _read_trader_payload(trader_id: str, compact: str = COMPACT) -> dict[str, Any]:
    """读一份交易员产物 JSON（只读）。

    功能：定位 `data/outputs/<紧凑日期>/trader_<id>_<日期>.json` 并解析。
    参数：
        trader_id: 账户标识（leftlong / rightlong / right）。
        compact: 紧凑 8 位日期。
    返回：解析后的字典。
    异常：文件缺失抛 FileNotFoundError。
    副作用：只读文件。
    """
    path = OUTPUTS_DIR / compact / f"trader_{trader_id}_{compact}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _to_candidate(row: dict[str, Any]) -> Candidate:
    """把产物里的一条候选字典还原成 `Candidate`。

    功能：供把真实产物喂回 `candidates_payload` 做镜像复核，不发明新值。
    参数：
        row: 产物 candidates 数组的一项。
    返回：`Candidate` 实例。
    异常：无。
    副作用：无。
    """
    return Candidate(
        code=str(row["code"]),
        name=str(row["name"]),
        reason=str(row["reason"]),
        tier=str(row["tier"]),
        structure_cents=row.get("structure_cents"),
    )


def test_A01_candidates_payload_mirrors_structure_cents() -> None:
    """A-01：含 structure_cents=18812 与 None 两条假 Candidate，两条均镜像、原字段不变。"""
    items = [
        Candidate(
            code="603986",
            name="兆易创新",
            reason="用例：有结构价",
            tier="",
            structure_cents=PICK_STRUCTURE_CENTS,
        ),
        Candidate(
            code="000001",
            name="平安银行",
            reason="用例：无结构价",
            tier="",
            structure_cents=None,
        ),
    ]
    payload = trader_view.candidates_payload(items)
    assert len(payload) == 2
    for row, item in zip(payload, items, strict=True):
        assert "structure_line_cents" in row
        assert row["structure_line_cents"] == row["structure_cents"]
        assert row["structure_line_cents"] == item.structure_cents
    assert payload[0]["structure_line_cents"] == PICK_STRUCTURE_CENTS
    assert payload[0]["structure_cents"] == PICK_STRUCTURE_CENTS
    assert payload[1]["structure_line_cents"] is None
    assert payload[1]["structure_cents"] is None
    # 既有五键一个不少，只多出 structure_line_cents 一键
    assert set(payload[0]) == {
        "code",
        "name",
        "tier",
        "reason",
        "structure_cents",
        "structure_line_cents",
    }


def test_A02_real_20261231_leftlong_248_candidates_mirror() -> None:
    """A-02：真实 20261231 左长 248 条候选经 candidates_payload 后逐条镜像。"""
    payload = _read_trader_payload("leftlong")
    candidates = payload["candidates"]
    assert len(candidates) == LEFTLONG_CANDIDATE_COUNT
    rebuilt = trader_view.candidates_payload([_to_candidate(row) for row in candidates])
    assert len(rebuilt) == LEFTLONG_CANDIDATE_COUNT
    for row, original in zip(rebuilt, candidates, strict=True):
        assert "structure_line_cents" in row
        assert row["structure_line_cents"] == original.get("structure_cents")
        assert row["structure_cents"] == original.get("structure_cents")
    by_code = {row["code"]: row for row in rebuilt}
    assert by_code[PICK_CODE]["structure_line_cents"] == PICK_STRUCTURE_CENTS
    # 右长与右交当日候选均为 0 条（需求 A-02 写死）
    assert _read_trader_payload("rightlong")["candidates"] == []
    assert _read_trader_payload("right")["candidates"] == []


def test_A02_old_artifact_without_key_still_readable() -> None:
    """A-02 补充：旧产物候选缺 structure_line_cents 键时仍可读、补镜像后齐键。"""
    row = {
        "code": "002201",
        "name": "九鼎新材",
        "tier": "",
        "reason": "旧产物样本",
        "structure_cents": 640,
    }
    assert "structure_line_cents" not in row
    rebuilt = trader_view.candidates_payload([_to_candidate(row)])
    assert rebuilt[0]["structure_line_cents"] == 640
    assert rebuilt[0]["structure_cents"] == 640


def test_A02_candidates_payload_keeps_other_fields_untouched() -> None:
    """A-02 补充：code/name/tier/reason 四个字段原样直传，不被改写。"""
    items = [
        Candidate(
            code="600930",
            name="华电新能",
            reason="六条全过、A 级",
            tier="A",
            structure_cents=414,
        )
    ]
    row = trader_view.candidates_payload(items)[0]
    assert row["code"] == "600930"
    assert row["name"] == "华电新能"
    assert row["tier"] == "A"
    assert row["reason"] == "六条全过、A 级"
    assert row["structure_cents"] == 414
    assert row["structure_line_cents"] == 414
