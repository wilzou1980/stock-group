"""W351 去掉交易员卡头「快照」来源徽标的守门用例。

功能：用户 2027-01-02 20:17 追加「快照那一行删除」——
      ① 服务端 _portfolio_source_badge("snapshot") 返回空串、不再渲染徽标；
      ② 前端 portfolio-date.js 的 BADGES.snapshot 为 null（不画徽标）；
      ③ 重算 / 不可用两态徽标保持不变；
      ④ 快照日三页（/、/trading、/screen）HTML 里不出现「快照」字样。
边界：
    - 纯函数用例用构造的快照，不碰库、不写盘；
    - 只读静态文件做结构对齐守卫。
异常：任一口径被破坏即 AssertionError。
副作用：无。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stockgroup.ui import render

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "stockgroup" / "ui" / "static" / "portfolio-date.js"


def test_snapshot_badge_is_gone() -> None:
    """快照态不再输出徽标；重算 / 不可用两态保持原样。"""
    assert render._portfolio_source_badge("snapshot") == ""
    assert 'badge--running">重算<' in render._portfolio_source_badge("replay")
    assert 'badge--fail">不可用<' in render._portfolio_source_badge("unavailable")
    assert render._portfolio_source_badge("unknown") == ""


def test_js_badges_snapshot_is_null() -> None:
    """前端 BADGES.snapshot 为 null（不画徽标），重算/不可用保留。"""
    js = JS.read_text(encoding="utf-8")
    assert "snapshot: null" in js
    assert 'replay: { kind: "running", text: "重算" }' in js
    assert 'unavailable: { kind: "fail", text: "不可用" }' in js
    assert 'snapshot: { kind: "ok", text: "快照" }' not in js


def _snapshot() -> dict[str, Any]:
    """造一份全 source=snapshot 的最小报表，供 _portfolio_blocks 渲染。"""
    accounts = [
        {
            "account_id": aid,
            "trader": title,
            "cash_cents": 10_000_000,
            "market_value_cents": 0,
            "total_asset_cents": 10_000_000,
            "source": "snapshot",
            "reason": None,
        }
        for aid, title in (
            ("leftlong", "左侧长期持有交易员"),
            ("right", "右侧交易员"),
            ("rightlong", "右侧长期持有交易员"),
        )
    ]
    return {
        "ok": True,
        "date": "2026-12-31",
        "accounts": accounts,
        "holdings": [],
        "available_dates": ["2026-12-31"],
        "error": None,
    }


def test_snapshot_blocks_have_no_snapshot_word() -> None:
    """快照日三块 HTML 不出现「快照」二字，卡头只留「N 只」。"""
    html = render._portfolio_blocks(_snapshot())
    assert "快照" not in html
    assert "badge--ok" not in html
    assert html.count("只<") >= 3
