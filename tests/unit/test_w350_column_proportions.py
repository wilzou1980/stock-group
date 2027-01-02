"""W350 逐页微调卡片列宽与比例的验收测试。

功能：把需求单《需求_20270102_逐页微调卡片列宽》A-01~A-05 的样式口径落成用例：
      持仓表 .grid 七列按百分比铺满（名称列 16% 不再吸收余量）；/screen 漏斗与
      A 档清单、/issues 断言与只数表、/trading 成交表的 table.data 均改为
      table-layout: fixed + 表头 width 比例；.tl__body 限可读行宽；交易员卡内
      空态框收窄居中；整份补丁仍无 max-width: 与 @media。
      只读磁盘上的 page-fixes.css，不起服务、不写盘。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED。
副作用：只读一个 CSS 文件。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

CSS_PATH = (
    Path(__file__).resolve().parents[2]
    / "stockgroup"
    / "ui"
    / "static"
    / "page-fixes.css"
)


def _css() -> str:
    """读出 page-fixes.css 全文。

    功能：只读一次文件，供各用例复用。
    参数：无。
    返回：CSS 全文字符串。
    异常：文件不存在时抛 OSError。
    副作用：只读。
    """
    return CSS_PATH.read_text(encoding="utf-8")


def _rule(css_text: str, selector: str) -> str:
    """抽出某个选择器的规则块（花括号内的声明）。

    功能：按选择器加左花括号定位并取到第一个配对的右花括号。
    参数：
        css_text: CSS 全文。
        selector: 精确选择器。
    返回：规则块内的声明文本。
    异常：选择器不存在时抛 AssertionError。
    副作用：无。
    """
    match = re.search(re.escape(selector) + r"\s*\{([^{}]*)\}", css_text, re.DOTALL)
    assert match is not None, f"page-fixes.css 缺少 {selector} 规则"
    return match.group(1)


def _section_widths(css_text: str, anchor: str) -> dict[int, int]:
    """取某个 section 锚点下各表头的 width 百分比。

    功能：按「th:nth-child(N) { width: X%; }」抽出各列百分比。
    参数：
        css_text: CSS 全文。
        anchor: section 的 aria-labelledby 锚点名。
    返回：{列序号: 百分比} 字典。
    异常：无（匹配不到即空字典，由断言判红）。
    副作用：无。
    """
    widths: dict[int, int] = {}
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css_text):
        if "th:nth-child(" not in selectors or "width:" not in body:
            continue
        if (
            f'[aria-labelledby="{anchor}"] table.data' not in selectors
            or "table.data th:nth-child(" not in selectors
        ):
            continue
        width = re.search(r"width:\s*(\d+)%;", body)
        if width is None:
            continue
        for num in re.findall(r"th:nth-child\((\d+)\)", selectors):
            widths[int(num)] = int(width.group(1))
    return widths


def test_grid_columns_are_percentages_not_fixed_px() -> None:
    """A-01：持仓表七列按百分比铺满 100%，不再用固定 px 把余量全给名称列。"""
    css_text = _css()
    assert re.search(r"\.grid colgroup \.c-code \{\s*width: \d+%;", css_text)
    assert re.search(r"\.grid colgroup \.c-name \{\s*width: \d+%;", css_text)
    assert re.search(r"\.grid colgroup \.c-mv \{\s*width: \d+%;", css_text)
    assert re.search(r"\.grid colgroup \.c-pl \{\s*width: \d+%;", css_text)
    for old in ("width: 45px;", "width: 56px;", "width: 67px;", "width: 76px;"):
        assert old not in _rule(css_text, ".grid colgroup .c-name") + _rule(
            css_text, ".grid colgroup .c-pl"
        ), f"旧固定宽度 {old} 不应留在名称列/浮盈亏列"


def test_funnel_and_candidate_column_proportions() -> None:
    """A-02/A-03：漏斗成因列 ≥40%，A 档清单三列为 40/20/40。"""
    css_text = _css()
    funnel = _section_widths(css_text, "screen-funnel")
    assert funnel == {1: 18, 2: 8, 3: 8, 4: 8, 5: 58}, funnel
    assert funnel[5] >= 40, "成因列应占主要宽度（≥40%）"
    assert all(funnel[i] <= 10 for i in (2, 3, 4)), "进/出/剔除应为窄列"
    cand = _section_widths(css_text, "screen-a")
    assert cand == {1: 40, 2: 20, 3: 40}, cand


def test_issues_and_trading_table_proportions() -> None:
    """A-04/A-05：断言说明列 ≥55%、状态列窄；只数表两列合理；历史 8 列合计 100%。"""
    css_text = _css()
    gates = _section_widths(css_text, "assert")
    assert gates[4] >= 55, f"说明列应主导（≥55%），实际 {gates}"
    assert gates[2] <= 12 and gates[3] <= 12, "状态与阻断下游列应收窄"
    assert sum(gates.values()) == 100, gates
    mode = _section_widths(css_text, "mode")
    assert mode[1] >= 60 and sum(mode.values()) == 100, mode
    hist = _section_widths(css_text, "trade-history")
    assert len(hist) == 8 and sum(hist.values()) == 100, hist
    assert hist[3] <= 10 and hist[7] <= 17, "方向与操作类型列不得被拉爆"


def test_timeline_body_limited_and_empty_box_centered() -> None:
    """A-04/A-05：时间线正文限可读行宽（≤760px）；交易员卡空态框收窄居中。"""
    css_text = _css()
    tl = _rule(css_text, ".timeline .tl__body")
    assert "max-inline-size: 760px" in tl, "时间线正文应限 760px 可读行宽"
    empty = _rule(css_text, ".trader-block > .empty")
    assert "width: 420px" in empty and "margin-inline: auto" in empty, (
        "交易员卡内空态框应收窄到 420px 并居中"
    )


def test_no_max_width_and_no_media_query_still_hold() -> None:
    """整份补丁仍不含 max-width: 与 @media（test_ui_server.py 守卫同口径）。"""
    css_text = _css()
    assert "max-width:" not in css_text
    assert "@media" not in css_text
    assert "max-inline-size: var(--page-max)" in _rule(css_text, ".page")
