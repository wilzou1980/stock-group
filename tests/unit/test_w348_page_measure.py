"""W348 正文版心限宽与顶栏对齐的验收测试。

功能：把需求单《需求_20270102_页面限宽比例优化》A-01/A-03/A-04 落成用例：
      page-fixes.css 的 .page 不再 max-inline-size: none，改为 var(--page-max)
      并 margin-inline: auto 居中；.topbar 的左右内边距跟随同一版心宽度，
      使标题/工具区与正文卡片左右缘对齐；整份补丁仍无 max-width: 与 @media。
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
    """抽出某个顶层选择器的规则块（花括号内的声明）。

    功能：按选择器加左花括号定位并取到第一个配对的花括号，避免用整篇文中
          的子串误判（例如 .page 也出现在 .pagehead 里）。
    参数：
        css_text: CSS 全文。
        selector: 精确选择器，如 ".page"。
    返回：规则块内的声明文本。
    异常：选择器不存在时抛 AssertionError。
    副作用：无。
    """
    match = re.search(re.escape(selector) + r"\s*\{([^{}]*)\}", css_text, re.DOTALL)
    assert match is not None, f"page-fixes.css 缺少 {selector} 规则"
    return match.group(1)


def test_page_is_capped_and_centered() -> None:
    """A-01：.page 上限为 --page-max 且左右自动居中，不再是 none。"""
    block = _rule(_css(), ".page")
    assert "max-inline-size: none" not in block, ".page 不得再占满主区"
    assert "max-inline-size: var(--page-max)" in block, ".page 上限应为 --page-max"
    assert "margin-inline: auto" in block, ".page 必须左右居中"
    assert "width: 100%" in block, ".page 仍应占满可用宽度再封顶"
    assert "padding: 32px 40px 96px" in block, "正文内边距不应改动（40px 左右留白）"


def test_topbar_follows_same_measure() -> None:
    """A-03：顶栏左右内边距按同一版心算式变化，与正文内容缘对齐。"""
    block = _rule(_css(), ".topbar")
    expected = "padding-inline: max(40px, calc((100% - var(--page-max)) / 2 + 40px))"
    assert expected in block, (
        "顶栏内边距应与 .page 同宽同留白（40px），否则标题与卡片左缘错位"
    )
    assert "padding: 0 40px" not in block, "旧的固定 40px 内边距已不再与限宽正文对齐"


def test_page_gutter_matches_topbar_floor() -> None:
    """A-03 一致性：顶栏算式里的 40px 下限与 .page 左右内边距同值。"""
    page = _rule(_css(), ".page")
    topbar = _rule(_css(), ".topbar")
    assert "padding: 32px 40px 96px" in page, "正文左右内边距应为 40px"
    assert "max(40px," in topbar, "顶栏内边距下限应为 40px，与正文一致"


def test_no_narrow_screen_rules_added() -> None:
    """A-04：补丁仍不含 max-width: 与 @media（产品只做桌面）。"""
    css_text = _css()
    assert "max-width:" not in css_text, "不得写 max-width 关键字"
    assert "@media" not in css_text, "不得写媒体查询"


def test_cards_stay_single_column() -> None:
    """A-03：.cards 仍单列 minmax(0,1fr)、gap 16px，未因限宽改回三列。"""
    block = _rule(_css(), ".cards")
    assert "grid-template-columns: minmax(0, 1fr)" in block, ".cards 应保持单列"
    assert "gap: 16px" in block, ".cards 间距应保持 16px"
    assert "repeat(3" not in block, ".cards 不得排三列"
