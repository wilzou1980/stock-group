"""W346 选股页 07 A 档清单改按全量明细 tier_main='A' 的验收测试。

功能：把需求单《需求_20270102_U1U2拍板落地》A-01~A-04 落成用例：
      read_screen_a 从当天全量明细 CSV 按原序取 tier_main 为 A 的行；
      _screen_candidates 表头为「标的 / 档位 / 结构线价（元）」三列；
      结构线价按 code 匹配交易员候选的 structure_line_cents（18812→188.12，
      未匹配/None/0/bool/非 int→「—」）；全量明细缺失或无 A 行给事实空态；
      /screen 整页不出现「建议买入价」。
      全部用临时目录里的 CSV/JSON 替身与内存 ui_data，不读真数据。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED。
副作用：在临时目录写 CSV 替身，不碰 data/。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockgroup import config
from stockgroup.ui import render, sources

AS_OF = "2026-12-31"
COMPACT = "20261231"


def _write_detail(outputs: Path, rows: list[tuple[str, str, str]]) -> Path:
    """在临时 outputs 下写一份全量明细 CSV（UTF-8 BOM，列与真产物同形）。

    功能：只写 UI 读取需要的三列 code/name/tier_main，另带两列无关列验证
          「按文件自身表头读取」；编码走 UTF-8 BOM，与真产物一致。
    参数：
        outputs: 临时 outputs 根目录。
        rows: (code, name, tier_main) 三元组列表，按 CSV 原序写入。
    返回：写好的 CSV 路径。
    异常：无。
    副作用：建目录并写一个 CSV 文件（仅临时目录）。
    """
    folder = outputs / COMPACT
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"全量明细_{COMPACT}.csv"
    lines = ["code,name,tier_main,close_cents,note"]
    lines += [f"{code},{name},{tier},0," for code, name, tier in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\n")
    return path


@pytest.fixture
def tmp_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 config.OUTPUTS_DIR 指向 tmp_path，避免读真产物。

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


def test_read_screen_a_keeps_csv_order_and_filters_tier_a(tmp_outputs: Path) -> None:
    """A-01：只收 tier_main 去空白后为 A 的行，按 CSV 原序返回 code/name。"""
    _write_detail(
        tmp_outputs,
        [
            ("600001", "甲", "A"),
            ("600002", "乙", "B"),
            ("600003", "丙", " A "),
            ("600004", "丁", "C"),
            ("600005", "戊", "a"),
        ],
    )
    result = sources.read_screen_a(AS_OF)
    assert result["ok"] is True
    assert result["error"] is None
    assert result["rows"] == [
        {"code": "600001", "name": "甲"},
        {"code": "600003", "name": "丙"},
    ]


def test_read_screen_a_missing_csv_is_fact_failure(tmp_outputs: Path) -> None:
    """A-04：全量明细缺失时 ok=False、rows 空，不改读别的来源。"""
    result = sources.read_screen_a(AS_OF)
    assert result["ok"] is False
    assert result["rows"] == []
    assert result["error"]


def test_read_screen_a_missing_columns_is_fact_failure(tmp_outputs: Path) -> None:
    """A-01：CSV 缺 code/name/tier_main 任一列时 ok=False，不抛异常。"""
    folder = tmp_outputs / COMPACT
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"全量明细_{COMPACT}.csv"
    path.write_text("code,name\n600001,甲\n", encoding="utf-8-sig", newline="\n")
    result = sources.read_screen_a(AS_OF)
    assert result["ok"] is False
    assert result["rows"] == []
    assert result["error"]


def _ui(screen_a: dict[str, Any], traders: list[dict[str, Any]]) -> dict[str, Any]:
    """造 _screen_candidates 用的内存 ui_data（只给 screen_a 与 plans）。

    功能：按真读取器形状组装 ui_data，供候选清单渲染断言。
    参数：
        screen_a: read_screen_a 形状的字典。
        traders: read_trader_plans 里的 traders 列表。
    返回：ui_data 字典。
    异常：无。
    副作用：无。
    """
    return {"screen_a": screen_a, "plans": {"traders": traders}}


def _trader(
    candidates: list[dict[str, Any]], name: str = "左侧长期持有交易员"
) -> dict[str, Any]:
    """造一位交易员的候选列表条目。

    功能：只填渲染用到的 trader_id/trader/candidates 三个键。
    参数：
        candidates: 候选字典列表。
        name: 交易员名称。
    返回：交易员条目字典。
    异常：无。
    副作用：无。
    """
    return {"trader_id": "leftlong", "trader": name, "candidates": candidates}


def test_screen_candidates_three_columns_and_price_matching() -> None:
    """A-02/A-03：三列表头、按 code 匹配结构线价，未匹配/None/0→「—」。"""
    a_rows = [
        {"code": "603986", "name": "兆易创新"},
        {"code": "600000", "name": "浦发银行"},
        {"code": "600001", "name": "邯郸钢铁"},
        {"code": "600002", "name": "未匹配"},
    ]
    traders = [
        _trader(
            [
                {
                    "code": "603986",
                    "name": "兆易创新",
                    "tier": "A",
                    "structure_line_cents": 18812,
                },
                {
                    "code": "600000",
                    "name": "浦发银行",
                    "tier": "",
                    "structure_line_cents": None,
                },
                {
                    "code": "600001",
                    "name": "邯郸钢铁",
                    "tier": "",
                    "structure_line_cents": 0,
                },
                {
                    "code": "600002",
                    "name": "未匹配",
                    "tier": "",
                    "structure_line_cents": True,
                },
            ]
        )
    ]
    html = render._screen_candidates(_ui({"ok": True, "rows": a_rows}, traders))
    assert "<th>标的</th>" in html
    assert "<th>档位</th>" in html
    assert '<th class="is-num">结构线价（元）</th>' in html
    assert "<th>交易员</th>" not in html, "交易员列已从表头去掉"
    assert html.count("<tr>") == 5, "表头 1 行 + 数据 4 行"
    assert '<td class="is-num">188.12</td>' in html
    assert "0.00" not in html, "None/0 必须是「—」，不得写 0.00"
    assert html.count('<td class="is-num">—</td>') == 3
    assert html.count('badge badge--a">A 档') == 4
    assert "建议买入价" not in html
    # 行序按 screen_a 传入顺序，不按候选顺序、不按 code 排序
    assert html.index("603986") < html.index("600000") < html.index("600001")


def test_screen_candidates_tier_comes_from_detail_not_plans() -> None:
    """A-01/A-03：候选 tier='' 但全量明细为 A 的也出现；候选 tier='A' 但不在明细的不出现。"""
    a_rows = [{"code": "600010", "name": "明细甲"}]
    traders = [
        _trader(
            [
                {
                    "code": "600010",
                    "name": "明细甲",
                    "tier": "",
                    "structure_line_cents": 1234,
                },
                {
                    "code": "600020",
                    "name": "候选乙",
                    "tier": "A",
                    "structure_line_cents": 9999,
                },
            ]
        )
    ]
    html = render._screen_candidates(_ui({"ok": True, "rows": a_rows}, traders))
    assert "600010" in html and "12.34" in html
    assert "600020" not in html, "不在全量明细 A 档的候选不得进清单"
    assert "99.99" not in html


def test_screen_candidates_empty_detail_and_no_a_rows_are_factual() -> None:
    """A-04：明细缺失与无 A 行都走空态，保留三账户候选计数，不写来源解释。"""
    traders = [
        _trader(
            [
                {
                    "code": "600010",
                    "name": "甲",
                    "tier": "A",
                    "structure_line_cents": 1234,
                }
            ]
        ),
        _trader([], name="右侧交易员"),
    ]
    missing = render._screen_candidates(
        _ui({"ok": False, "rows": [], "error": "文件不存在"}, traders)
    )
    assert "A 档清单暂无数据" in missing
    assert "左侧长期持有交易员 1 只" in missing
    assert "右侧交易员 0 只" in missing
    assert "600010" not in missing and "12.34" not in missing
    assert "文件不存在" not in missing, "空态不回显读取错误里的路径"
    none_a = render._screen_candidates(_ui({"ok": True, "rows": []}, traders))
    assert "当日没有 A 档标的" in none_a
    assert "左侧长期持有交易员 1 只" in none_a
    assert "600010" not in none_a


def test_screen_page_renders_a_rows_and_no_suggested_buy_price() -> None:
    """A-02：/screen 整页含三列表头与 A 行价格，且不含「建议买入价」。"""
    ui = _ui(
        {"ok": True, "rows": [{"code": "600010", "name": "明细甲"}]},
        [
            _trader(
                [
                    {
                        "code": "600010",
                        "name": "明细甲",
                        "tier": "A",
                        "structure_line_cents": 18812,
                    }
                ]
            )
        ],
    )
    ui["screen"] = {
        "ok": True,
        "as_of": AS_OF,
        "pool": 4421,
        "main": {"A": 17, "B": 57, "C": 32, "D": 4315, "sum": 4421},
        "east": None,
        "funnel": [],
    }
    ui["watchlist"] = {"state": "ok", "rows": 1, "as_of": AS_OF, "error": None}
    page = render.render_page(
        {"as_of": AS_OF, "run_date": "2027-01-02", "ui_data": ui}, "/screen"
    )
    assert "建议买入价" not in page
    assert "结构线价（元）" in page
    assert "600010" in page and "188.12" in page
    assert page.count('class="section__num"') == 4
