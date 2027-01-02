"""W342 选股页 A 档清单「结构线价」列的 UI 验收测试。

功能：把需求单《需求_20270102_选股页A类清单结构线价》A-03~A-06 的骨架
      断言落成用例：read_trader_plans 透传 structure_line_cents（缺键/非整数
      为 None）、_screen_candidates 表头与 188.12 /「—」格式、真快照空态不造数、
      /screen 其余四块与 /trading、/、/issues 不受影响。
      全部用临时目录里的 JSON 替身与内存 ui_data，不读真库、不写真实 outputs。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED。
副作用：在 tmp_path 临时目录写 trader JSON，不碰 data/。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup import config
from stockgroup.ui import render, sources

AS_OF = "2026-12-31"
COMPACT = "20261231"


def _write_trader(outputs: Path, trader_id: str, payload: dict[str, Any]) -> None:
    """在临时 outputs 目录下写一份 trader 产物 JSON。

    功能：按 config.OUTPUTS_DIR/<COMPACT>/trader_<id>_<COMPACT>.json 命名落盘，
          供 read_trader_plans 读取；只写 tmp_path。
    参数：
        outputs: 临时 outputs 根目录。
        trader_id: 账户主键（rightlong/leftlong/right）。
        payload: trader 产物字典。
    返回：无。
    异常：无。
    副作用：在 tmp_path 下建目录并写一个 JSON 文件。
    """
    folder = outputs / COMPACT
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"trader_{trader_id}_{COMPACT}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


@pytest.fixture
def tmp_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 config.OUTPUTS_DIR 指向 tmp_path，避免读真库产物。

    功能：用 monkeypatch 临时替换 OUTPUTS_DIR，用例结束自动还原。
    参数：
        tmp_path: pytest 临时目录。
        monkeypatch: pytest 补丁器。
    返回：临时 outputs 根目录。
    异常：无。
    副作用：只改进程内 config.OUTPUTS_DIR 指向。
    """
    outputs = tmp_path / "outputs"
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)
    return outputs


def test_read_trader_plans_passes_structure_line_cents(tmp_outputs: Path) -> None:
    """A-03：UI 读取层透传 structure_line_cents，逐值比对不补不算。"""
    _write_trader(
        tmp_outputs,
        "leftlong",
        {
            "trader": "左侧长期持有交易员",
            "as_of": AS_OF,
            "orders": [],
            "candidates": [
                {
                    "code": "603986",
                    "name": "兆易创新",
                    "tier": "",
                    "structure_cents": 18812,
                    "structure_line_cents": 18812,
                },
                {
                    "code": "600036",
                    "name": "招商银行",
                    "tier": "",
                    "structure_cents": 4224,
                    "structure_line_cents": 4224,
                },
            ],
        },
    )
    result = sources.read_trader_plans(AS_OF)
    assert result["ok"] is True
    left = next(t for t in result["traders"] if t["trader_id"] == "leftlong")
    assert left["ok"] is True
    items = left["candidates"]
    assert len(items) == 2
    assert items[0] == {
        "code": "603986",
        "name": "兆易创新",
        "tier": "",
        "structure_line_cents": 18812,
    }
    assert items[1]["structure_line_cents"] == 4224
    assert "structure_cents" not in items[1], "裁切后的候选只保留契约四列"


def test_read_trader_plans_old_artifact_missing_key_is_none(tmp_outputs: Path) -> None:
    """A-03：旧产物没有 structure_line_cents 键时按 None，不从 structure_cents 反推。"""
    _write_trader(
        tmp_outputs,
        "leftlong",
        {
            "trader": "左侧长期持有交易员",
            "as_of": AS_OF,
            "orders": [],
            "candidates": [
                {
                    "code": "002155",
                    "name": "湖南黄金",
                    "tier": "",
                    "structure_cents": 1610,
                }
            ],
        },
    )
    result = sources.read_trader_plans(AS_OF)
    left = next(t for t in result["traders"] if t["trader_id"] == "leftlong")
    item = left["candidates"][0]
    assert item["structure_line_cents"] is None, (
        "缺键必须为 None，不得从 structure_cents 补值"
    )


def test_read_trader_plans_non_int_structure_line_is_none(tmp_outputs: Path) -> None:
    """A-03：structure_line_cents 非整数（字符串/bool/None）一律按 None。"""
    _write_trader(
        tmp_outputs,
        "leftlong",
        {
            "trader": "左侧长期持有交易员",
            "as_of": AS_OF,
            "orders": [],
            "candidates": [
                {
                    "code": "600001",
                    "name": "甲",
                    "tier": "",
                    "structure_line_cents": "18812",
                },
                {
                    "code": "600002",
                    "name": "乙",
                    "tier": "",
                    "structure_line_cents": True,
                },
                {
                    "code": "600003",
                    "name": "丙",
                    "tier": "",
                    "structure_line_cents": None,
                },
                {
                    "code": "600004",
                    "name": "丁",
                    "tier": "",
                    "structure_line_cents": 1.5,
                },
            ],
        },
    )
    result = sources.read_trader_plans(AS_OF)
    left = next(t for t in result["traders"] if t["trader_id"] == "leftlong")
    values = [item["structure_line_cents"] for item in left["candidates"]]
    assert values == [None, None, None, None]


def test_screen_candidates_header_and_price_formatting() -> None:
    """A-04（W346 改口径后）：三列表头含「结构线价（元）」，18812→188.12，None/0→「—」。

    清单行改取全量明细 A 行，价格仍按 code 匹配交易员候选的 structure_line_cents。
    """
    rows = [
        {
            "trader_id": "leftlong",
            "ok": True,
            "trader": "左侧长期持有交易员",
            "as_of": AS_OF,
            "summary": {},
            "sell_orders": [],
            "buy_orders": [],
            "candidates": [
                {
                    "code": "603986",
                    "name": "兆易创新",
                    "tier": "A",
                    "structure_line_cents": 18812,
                },
                {
                    "code": "600000",
                    "name": "浦发银行",
                    "tier": "A",
                    "structure_line_cents": None,
                },
                {
                    "code": "600001",
                    "name": "邯郸钢铁",
                    "tier": "A",
                    "structure_line_cents": 0,
                },
            ],
        }
    ]
    ui = {
        "plans": {"traders": rows},
        "screen_a": {
            "ok": True,
            "rows": [
                {"code": "603986", "name": "兆易创新"},
                {"code": "600000", "name": "浦发银行"},
                {"code": "600001", "name": "邯郸钢铁"},
            ],
        },
    }
    html = render._screen_candidates(ui)
    assert "结构线价（元）" in html
    assert "<th>标的</th><th>档位</th>" in html
    assert "<th>交易员</th>" not in html
    assert "188.12" in html
    assert "0.00" not in html, "None/0 必须是「—」，不得写 0.00"
    assert html.count("—") >= 2
    assert "建议买入价" not in html
    assert 'class="is-num">188.12</td>' in html


def test_screen_candidates_no_tier_a_empty_state_keeps_counts() -> None:
    """A-05（W346 改口径后）：明细无 A 行时仍写空态与三账户候选数，不退回候选。"""
    rows = [
        {
            "trader_id": "leftlong",
            "ok": True,
            "trader": "左侧长期持有交易员",
            "as_of": AS_OF,
            "summary": {},
            "sell_orders": [],
            "buy_orders": [],
            "candidates": [
                {
                    "code": "603986",
                    "name": "兆易创新",
                    "tier": "",
                    "structure_line_cents": 18812,
                }
            ],
        }
    ]
    ui = {"plans": {"traders": rows}, "screen_a": {"ok": True, "rows": []}}
    html = render._screen_candidates(ui)
    assert "当日没有 A 档标的" in html
    assert "左侧长期持有交易员 1 只" in html
    assert "188.12" not in html, "空态不得出现价格行"
    assert "603986" not in html, "tier='' 不得升级成 A 档"


def test_screen_page_has_no_suggested_buy_price_words() -> None:
    """A-04/A-05：/screen 整页不含「建议买入价」字样，四块仍在。"""
    snap = {
        "as_of": AS_OF,
        "run_date": "2027-01-02",
        "ui_data": {
            "screen": {
                "ok": True,
                "as_of": AS_OF,
                "pool": 4421,
                "main": {"A": 17, "B": 57, "C": 32, "D": 4315, "sum": 4421},
                "east": None,
                "funnel": [],
            },
            "watchlist": {"state": "ok", "rows": 1101, "as_of": "2026-12-24"},
            "plans": {"traders": []},
        },
    }
    page = render.render_page(snap, "/screen")
    assert "建议买入价" not in page
    assert "结构线价" in page or "结构线价（元）" not in page
    assert "选股结果 · 口径选择" in page
    assert "筛选取舍漏斗" in page
    assert "A 档清单（可买）" in page
    assert "pct_watchlist 观察名单" in page
    assert page.count('class="section__num"') == 4


def test_other_pages_do_not_gain_structure_line_text() -> None:
    """A-06：/trading、/、/issues 不因本单多出「结构线价」字样。"""
    snap = {
        "as_of": AS_OF,
        "run_date": "2027-01-02",
        "ui_data": {
            "screen": {"ok": False},
            "watchlist": {"state": "missing", "error": "no table"},
            "plans": {"traders": []},
            "portfolio": {
                "ok": True,
                "date": AS_OF,
                "accounts": [
                    {
                        "account_id": "rightlong",
                        "cash_cents": 1,
                        "market_value_cents": 0,
                        "total_asset_cents": 1,
                        "source": "snapshot",
                        "reason": "",
                    }
                ],
                "holdings": [],
                "available_dates": [AS_OF],
            },
            "accounts": {"rows": []},
            "holdings": {"rows": []},
            "trades": {"ok": True, "rows": []},
        },
        "bar": {"ok": True, "kinds": [], "total_rows": 0, "error": None},
        "progress": {
            "ok": True,
            "state": "IDLE",
            "stale": False,
            "lock_held": False,
            "stalled": False,
            "run_date": None,
            "error": None,
            "progress": None,
        },
        "caliber": {"ok": False, "rows": [], "error": "无数据"},
        "gaps": {"ok": False, "dates": [], "dir": "", "error": "无数据"},
    }
    for route in ("/trading", "/", "/issues"):
        page = render.render_page(snap, route)
        assert "结构线价" not in page, f"{route} 不应出现结构线价"
