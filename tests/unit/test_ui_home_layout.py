"""W149 首页按设计稿重排的验收测试（骨架 / 卡片 / 7 列 / 曲线 / 弹窗）。

功能：把 `docs/设计/UI规范_首页_20261220.md` §三~§七、§八 的硬指标写成断言：
      顶栏单行、区块标题无编号、三张等宽卡、两段式 KPI、7 列定宽明细、
      满宽 SVG 曲线、右下 48 高按钮、9 阶段五态弹窗、焦点环与桌面-only。
      全部用内存里构造的报表数据渲染，不读真库、不写磁盘。
参数：无（pytest 用例）。
返回：无。
异常：断言失败即 FAILED（每条都对应一条可复核的设计指标）。
副作用：只读磁盘上的 render.py / page-fixes.css / run-panel.js。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from stockgroup.ui import render

ROOT = Path(__file__).resolve().parents[2]
CSS = ROOT / "stockgroup" / "ui" / "static" / "page-fixes.css"
RUN_JS = ROOT / "stockgroup" / "ui" / "static" / "run-panel.js"

# §5.9 九个阶段名（逐字，顺序固定；W283 把「发邮件」移出 run 编排，阶段数 10→9）
STAGE_LABELS: tuple[str, ...] = (
    "准备快照",
    "采集行情",
    "派生层生产",
    "派生层灌库",
    "数据门禁",
    "选股",
    "交易员决策",
    "全轮校验",
    "出报告",
)

# 首页可见文本里一个都不许出现的词（W149 派工单第 8 条 + 设计稿 §八）
FORBIDDEN_PAGE_WORDS: tuple[str, ...] = (
    "account.cash_cents",
    "cash_cents",
    "market_value_cents",
    "total_asset_cents",
    "read_portfolio_on",
    "metric__foot",
    "section__num",
    "pagehead",
    "一天的事",
    "python -m stockgroup",
    "--commit",
    "仅限只读",
    "不提交",
    "完整流水线",
    "流水线",
    "启动复盘",
    "bar 表",
    "tradable_pool",
    "全池标的",
    "日 K 行数",
)


def _accounts() -> list[dict[str, Any]]:
    """构造三位交易员的报表账户行（数值取自 2026-12-18 真库口径）。

    功能：两个有明细、一个空仓，覆盖三张卡与空态两种形态。
    参数：无。
    返回：accounts 列表。
    异常：无。
    副作用：无。
    """
    return [
        {
            "account_id": "leftlong",
            "trader": "左侧长期持有交易员",
            "cash_cents": 81_175,
            "market_value_cents": 119_140_00,
            "total_asset_cents": 120_221_75,
            "source": "snapshot",
            "reason": "",
        },
        {
            "account_id": "right",
            "trader": "右侧交易员",
            "cash_cents": 200_000_00,
            "market_value_cents": 0,
            "total_asset_cents": 200_000_00,
            "source": "snapshot",
            "reason": "",
        },
        {
            "account_id": "rightlong",
            "trader": "右侧长期持有交易员",
            "cash_cents": 72_574_58,
            "market_value_cents": 6_211_200,
            "total_asset_cents": 78_785_78,
            "source": "snapshot",
            "reason": "",
        },
    ]


def _payload() -> dict[str, Any]:
    """构造一份最小可用的报表返回体。

    功能：三账户 + 两行明细 + 两个可用交易日；足够渲染三张卡与日期下拉。
    参数：无。
    返回：报表字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": True,
        "date": "2026-12-18",
        "available_dates": ["2026-12-18", "2026-12-07"],
        "accounts": _accounts(),
        "holdings": [
            {
                "account_id": "leftlong",
                "code": "600362",
                "name": "江西铜业",
                "qty": 2100,
                "cost_total_cents": 3_500_00,
                "last_cents": 3_128,
                "market_value_cents": 6_568_800,
                "profit_cents": 335_800,
            },
            {
                "account_id": "rightlong",
                "code": "600585",
                "name": "海螺水泥",
                "qty": 600,
                "cost_total_cents": 10_000_00,
                "last_cents": 10_352,
                "market_value_cents": 6_211_200,
                "profit_cents": 211_200,
            },
        ],
    }


@pytest.fixture(scope="module")
def page_html() -> str:
    """渲染一份首页 HTML（带持仓报表，不读真库）。

    功能：把 `_payload()` 塞进 ui_data 后调 `render._page_index()`。
    参数：无。
    返回：首页 HTML。
    异常：无。
    副作用：无。
    """
    snap = {
        "as_of": "2026-12-18",
        "ui_data": {
            "portfolio": _payload(),
            "equity": {
                "ok": True,
                "error": None,
                "points": [
                    {
                        "date": "2026-12-14",
                        "total_asset_cents": 58_900_00,
                        "nav_pct": "-2.55%",
                    },
                    {
                        "date": "2026-12-15",
                        "total_asset_cents": 58_950_00,
                        "nav_pct": "-2.42%",
                    },
                    {
                        "date": "2026-12-16",
                        "total_asset_cents": 58_880_00,
                        "nav_pct": "-2.53%",
                    },
                    {
                        "date": "2026-12-17",
                        "total_asset_cents": 58_800_00,
                        "nav_pct": "-2.67%",
                    },
                    {
                        "date": "2026-12-18",
                        "total_asset_cents": 58_707_13,
                        "nav_pct": "-2.15%",
                    },
                ],
            },
        },
    }
    return render._page_index(snap)


@pytest.fixture(scope="module")
def css_text() -> str:
    """读出 page-fixes.css 全文（只读）。"""
    return CSS.read_text(encoding="utf-8")


def _block(html: str, account_id: str) -> str:
    """按 data-account 截出单张卡片。"""
    match = re.search(
        rf'<article class="trader-block" data-account="{account_id}">(.*?)</article>',
        html,
        re.DOTALL,
    )
    assert match is not None, f"找不到账户 {account_id} 的卡片"
    return match.group(1)


def test_home_has_rail_and_no_topbar_nav(page_html: str) -> None:
    """W301 改判（需求单 2026-12-21 §一.1 / A-01）：
    导航从顶栏横排改回左侧竖栏——`.app > .rail + .main` 恢复，
    顶栏只留标题与工具区，不再有 `topbar__nav` 横排导航与品牌链接。
    """
    assert page_html.count('<header class="topbar">') == 1, "顶栏应恰好 1 个"
    assert 'class="app"' in page_html, "整页骨架应恢复 .app 两栏（竖栏 + 主区）"
    assert 'class="rail"' in page_html, "应恢复左侧竖栏 nav.rail"
    assert page_html.count('class="rail__link"') == 4, "导航应恰好 4 条"
    assert page_html.count('aria-current="page"') == 1, "当前页标记应恰好 1 处"
    assert 'class="rail__brand"' in page_html, "竖栏缺品牌"
    assert 'class="rail__foot"' in page_html, "竖栏缺底部脚注"
    assert 'class="topbar__nav"' not in page_html, "顶栏不得再放横排导航"
    assert 'class="topbar__brand"' not in page_html, "顶栏不再有品牌链接（品牌在竖栏）"
    assert 'class="topbar__title"' in page_html, "顶栏应保留页面标题"
    assert 'id="dateFilter"' in page_html, "顶栏缺交易日下拉"
    assert 'id="dataChip"' in page_html, "顶栏缺数据日短标签"
    assert 'class="pagehead"' not in page_html, "页首大标题仍不出现"


def test_sections_have_no_numbers_or_kickers(page_html: str) -> None:
    """W301 改判（需求单 2026-12-21 §一.2 / A-02）：
    首页去掉「资金曲线」整块后只剩一个区块标题「持仓情况」；
    标题仍不带 01/02 编号、不带 kicker、不带长句来源说明。
    """
    assert page_html.count('class="sec-head"') == 1, "应恰好一个区块标题行"
    assert "section__num" not in page_html, "区块标题不得带编号"
    assert page_html.count('class="sec-head__title"') == 1, "区块标题应恰好一个"
    assert "持仓情况" in page_html
    assert "资金曲线" not in page_html, "首页不得再出现「资金曲线」字样的整块"
    assert "curveTitle" not in page_html, "资金曲线的锚点 id 不应出现"
    assert "kicker" not in page_html, "区块标题不得带回目词"


def test_holdings_render_three_cards(page_html: str, css_text: str) -> None:
    """W301 改判（需求单 2026-12-21 §一.2 / A-02）：三张卡由三列并排改为
    单列竖排（`.cards` 改单列），每张占满内容宽，仍无阴影。"""
    assert page_html.count('<article class="trader-block"') == 3, "应渲染三张卡"
    assert page_html.count('class="cards"') == 1, "三张卡外层应是一个 .cards 网格"
    cards = re.search(r"\.cards \{[^}]*\}", css_text, re.DOTALL)
    assert cards is not None, "缺少 .cards 规则"
    assert "grid-template-columns: minmax(0, 1fr)" in cards.group(0) or (
        "grid-template-columns: 1fr" in cards.group(0)
    ), "W301：.cards 应为单列（三条交易员卡上下排列）"
    assert "repeat(3" not in cards.group(0), "W301：.cards 不得再排三列"
    assert "gap: 16px" in css_text, ".cards 的间距应是 16"
    for account_id in ("leftlong", "right", "rightlong"):
        assert f'data-account="{account_id}"' in page_html
    block = _block(page_html, "leftlong")
    assert "box-shadow" not in block, "卡片不得用阴影（设计稿明确无阴影）"


def test_detail_table_is_seven_fixed_columns(page_html: str, css_text: str) -> None:
    """§5.3：7 列顺序逐字、colgroup 定宽、13px、32px 行高、只有横线。"""
    headers = ["代码", "名称", "股数", "成本价", "现价", "市值", "浮盈亏"]
    block = _block(page_html, "leftlong")
    found = re.findall(r'<th scope="col"[^>]*>(.*?)</th>', block)
    assert found == headers, f"7 列表头顺序应逐字为 {headers}，实际 {found}"

    cols = re.findall(r'<col class="(c-[a-z]+)">', block)
    assert cols == ["c-code", "c-name", "c-qty", "c-cost", "c-last", "c-mv", "c-pl"]
    # W350（2027-01-02）：旧口径按固定 px 定宽（45/56/45/45/45/67/76=379px），
    # 在 1066 内容宽下 687px 余量全灌给「名称」列；现改为按百分比铺满，
    # 名称列只占 16% 且不再吸收余量。这里按新口径断言七列百分比合计 100%。
    widths = {}
    for name, cls in (
        ("c-code", ".c-code"),
        ("c-name", ".c-name"),
        ("c-qty", ".c-qty"),
        ("c-cost", ".c-cost"),
        ("c-last", ".c-last"),
        ("c-mv", ".c-mv"),
        ("c-pl", ".c-pl"),
    ):
        if name in ("c-qty", "c-cost", "c-last"):
            match = re.search(
                r"\.grid colgroup \.c-qty,\s*\.grid colgroup \.c-cost,\s*"
                r"\.grid colgroup \.c-last \{\s*width: (\d+)%;",
                css_text,
            )
        else:
            match = re.search(
                rf"\.grid colgroup {re.escape(cls)} \{{\s*width: (\d+)%;", css_text
            )
        assert match is not None, f"{name} 应按百分比定宽"
        widths[name] = int(match.group(1))
    assert sum(widths.values()) == 100, f"七列百分比应合计 100%，实际 {widths}"
    assert widths["c-name"] == 16, "名称列应只占 16%，不再吸收余量"
    assert widths["c-name"] >= 8, "名称列不得窄于 8%（约 90px，4 字名不截断）"
    assert "font-size: 13px" in css_text
    assert "height: 32px" in css_text
    assert "border-collapse: collapse" in css_text


def test_empty_account_is_one_colspan_row(page_html: str) -> None:
    """§5.3：空仓只给一行 colspan=7 的居中灰字，不画表头。"""
    block = _block(page_html, "right")
    assert '<td class="empty" colspan="7">当前空仓</td>' in block
    assert "<thead" not in block, "空仓不该画表头"
    assert "200,000.00" in block, "空仓账户资产应等于现金"


def test_kpi_is_two_stage(page_html: str, css_text: str) -> None:
    """资产总额（元）28px 独占一行；持仓总额（元）/ 现金（元）/ 持仓浮盈亏（元）
    16px 三列（用户 2027-01-02 19:26 下令），且不印字段名。"""
    assert page_html.count('class="kpi kpi--lead"') == 3, "每张卡一个主数字"
    assert page_html.count('class="kpi-small"') == 9, "每张卡三个次数字"
    assert page_html.count('class="kpi-row"') == 3, "每张卡一行三列次数字"
    for label in ("资产总额（元）", "持仓总额（元）", "现金（元）", "持仓浮盈亏（元）"):
        assert page_html.count(f">{label}<") == 3, f"{label} 应在三张卡各出现一次"
    heads = re.findall(r'<span class="card__meta">(.*?)</span></header>', page_html)
    assert len(heads) == 3, "每张卡应有一个卡头小字"
    assert all("浮盈亏" not in head for head in heads), "卡头只留只数，不再放浮盈亏"
    assert ".kpi-lead" in css_text and "font-size: 28px" in css_text
    assert "font-size: 16px" in css_text
    assert "metric__" not in page_html, "旧的三列指标卡结构必须全部移除"
    assert "现金 + 持仓市值" not in page_html and "Σ 持仓市值" not in page_html


def test_curve_is_removed_from_homepage(page_html: str, css_text: str) -> None:
    """W301 改判（需求单 2026-12-21 §一.2 / A-02）：首页不再渲染「资金曲线」整块
    ——标题、SVG、网格线、读屏降级表格一处都不出现；`.curve-svg` 样式仍在
    page-fixes.css 里（`_curve_block` 等函数保留给其他视图/测试用，页面不渲染）。
    """
    assert page_html.count('class="curve-svg"') == 0, "首页不得再渲染资金曲线 SVG"
    assert page_html.count('class="curve-grid"') == 0, "曲线网格线不应出现"
    assert '<table class="sr-only">' not in page_html, "曲线读屏降级表格不应出现"
    assert "资金曲线" not in page_html, "标题不得出现"
    assert "curveTitle" not in page_html, "锚点不得出现"
    assert page_html.count('tabindex="0"') == 0, "首页不再有曲线数据点聚焦"
    assert ".curve-svg" in css_text and "height: 240px" in css_text


def test_dock_button_is_fixed_bottom_right(page_html: str, css_text: str) -> None:
    """§5.8：右下角 48 高的主色实心按钮，距右/下各 24，文案「更新数据」。"""
    assert re.search(r'<button[^>]*id="run-launch"[^>]*>更新数据</button>', page_html)
    assert page_html.count('id="run-launch"') == 1, "右下角只允许一个主按钮"
    assert re.search(r"\.launch-dock \{[^}]*position: fixed;", css_text, re.DOTALL)
    assert re.search(r"\.launch-dock \{[^}]*right: 24px;", css_text, re.DOTALL)
    assert re.search(r"\.launch-dock \{[^}]*bottom: 24px;", css_text, re.DOTALL)
    # 按钮本体不带附加类（W137b 定），48px 由 `.launch-dock > .btn` 兜住
    assert re.search(
        r"\.launch-dock > \.btn \{[^}]*min-height: 48px;", css_text, re.DOTALL
    )


def test_dialog_skeleton_is_nine_stage_and_clean(page_html: str) -> None:
    """§5.9：弹窗骨架按 9 阶段预留（阶段行由脚本按规范填），且不露命令与堆栈。

    阶段名与五态徽标是脚本里的常量，逐字校验放在 `test_static_js_matches_dialog_spec`；
    这里管骨架：进度上限 9、空阶段列表由 JS 填充、正文无命令/堆栈/强制参数。
    """
    dialog = page_html.split('<dialog class="modal"', 1)[-1]
    assert 'aria-valuemax="9"' in dialog, "总进度条上限必须是 9 个阶段"
    assert "第 0 / 9 阶段" in dialog, "初始进度文案应为「第 0 / 9 阶段」"
    assert 'id="stepList"' in dialog, "缺阶段列表容器"
    for banned in ("python", "stockgroup.", ".py", "Traceback", "--commit", "--force"):
        assert banned not in dialog, f"弹窗正文不得出现 {banned}"


def test_static_js_matches_dialog_spec() -> None:
    """run-panel.js 的阶段名与五态徽标必须和规范逐字一致。"""
    source = RUN_JS.read_text(encoding="utf-8")
    for label in STAGE_LABELS:
        assert f'label: "{label}"' in source, f"run-panel.js 缺阶段「{label}」"
    for badge in ("待开始", "进行中", "已完成", "失败", "已跳过（未要求发信）"):
        assert f'"{badge}"' in source, f"run-panel.js 缺徽标文案「{badge}」"


def test_page_has_no_forbidden_words(page_html: str) -> None:
    """W149 派工单第 8 条：20 个禁用词在首页整页文本里逐条为 0。"""
    visible = re.sub(r"<[^>]+>", " ", page_html)
    hits = {word: visible.count(word) for word in FORBIDDEN_PAGE_WORDS}
    hit = {word: n for word, n in hits.items() if n}
    assert hit == {}, f"首页仍含禁用词：{hit}"


def test_accessibility_rules_present(page_html: str, css_text: str) -> None:
    """§七：焦点环 2px、跳转链接、语义标签、无窄屏媒体查询。

    W301 改判：首页只剩「持仓情况」一个区块标题，h2 变为 1 个
    （另加弹窗里的 modal__title；三张卡标题仍是 h3）。
    """
    assert 'class="skip-link"' in page_html
    assert page_html.count("<h2") >= 1 and "<h3" in page_html
    assert ":focus-visible" in css_text and "outline: 2px solid #3d5a92" in css_text
    assert "@media" not in css_text, "桌面-only：不得出现媒体查询"
