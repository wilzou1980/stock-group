"""简报条件监控段的契约用例（D-10 / D-11，`daily-write-gaps-contracts.md` §2.4）。

功能：
    守住 `report/brief.py::_render_account` 的两条硬约束——
    ① 第四段内出现「**条件监控（次日）**」子段，有行渲染成表、空账户写「无」；
    ② 十节标题 `BRIEF_SECTION_TITLES` 逐字不变（长度仍 10，顺序与文案不变）。
    `render_brief` 要完整的 `ReportModel`，本文件提供最小合法构造（附件非空、
    账户 3 位），不 import 实现内部的文案常量当期望。

参数：无（pytest 收集）。
返回：无。
异常：断言失败即 AssertionError。
副作用：无（纯内存对象，不碰文件与数据库）。

金额一律整数分；比率用 Decimal。
"""

from __future__ import annotations

from decimal import Decimal

from stockgroup.report import brief as brief_mod
from stockgroup.report.brief import render_brief
from stockgroup.report.model import (
    BRIEF_SECTION_TITLES,
    AccountSummary,
    Attachment,
    DataMeta,
    FunnelStat,
    MonitorLine,
    ReportModel,
    ScreenSummary,
    TeamSummary,
    TierCounts,
)

# 契约 §2.4 逐字规定的子段标题——异源字面量，不从实现 import
EXPECTED_MONITOR_TITLE: str = "**条件监控（次日）**"

# 契约要求十节标题逐字不变——异源字面量（十节，顺序固定）
EXPECTED_SECTION_TITLES: tuple[str, ...] = (
    "一、当日结论",
    "二、逐人四段",
    "三、团队合计",
    "四、次日交易计划汇总",
    "五、筛选摘要",
    "六、数据与口径变更",
    "七、待用户拍板",
    "八、附件清单",
    "九、Chief 独立复核记录",
    "十、收尾记录与跳过标记",
)


def _account(
    trader_id: str,
    trader_name: str,
    monitors: tuple[MonitorLine, ...],
) -> AccountSummary:
    """构造一个最小合法账户摘要。

    功能：给渲染用例提供三个账户，只有 `monitors` 随用例变化，其余字段固定。
    参数：
        trader_id: 账户标识。
        trader_name: 中文名。
        monitors: 条件监控行。
    返回：
        AccountSummary 实例。
    异常：无。
    副作用：无。
    """
    return AccountSummary(
        trader_id=trader_id,
        trader_name=trader_name,
        total_asset_cents=20000000,
        principal_cents=20000000,
        profit_cum_cents=0,
        profit_cum_pct=Decimal(0),
        profit_day_cents=0,
        profit_day_pct=Decimal(0),
        cash_cents=20000000,
        market_value_cents=0,
        prev_total_cents=20000000,
        holdings=(),
        orders=(),
        monitors=monitors,
        trades=(),
        candidate_count=0,
    )


def _model(accounts: tuple[AccountSummary, ...]) -> ReportModel:
    """构造一份最小合法报告模型。

    功能：三个账户齐备、附件非空（渲染入口的两条前置校验），其余子结构给中性值。
    参数：
        accounts: 三个账户摘要。
    返回：
        ReportModel 实例。
    异常：无。
    副作用：无。
    """
    zero_tier = TierCounts(tier_a=0, tier_b=0, tier_c=0, tier_d=0, pool=0)
    return ReportModel(
        as_of="2026-12-11",
        as_of_compact="20261211",
        weekday_text="周五",
        accounts=accounts,
        team=TeamSummary(
            total_asset_cents=60000000,
            cash_cents=60000000,
            market_value_cents=0,
            profit_cum_cents=0,
            profit_cum_pct=Decimal(0),
            profit_day_cents=0,
            profit_day_pct=Decimal(0),
            prev_total_cents=60000000,
            principal_cents=60000000,
            holding_count=0,
        ),
        screen=ScreenSummary(
            main=zero_tier,
            east=zero_tier,
            m1_mode_full=0,
            m1_mode_lite=0,
            m1_mode_none=0,
            board_other=0,
        ),
        funnel=FunnelStat(
            total=0,
            qual=0,
            no_data=0,
            too_short=0,
            pool_out=0,
            no_shape=0,
            graded=0,
            no_break=0,
        ),
        calibers=(),
        data_meta=DataMeta(
            last_day="2026-12-11", stocks=0, fail=0, mismatch=0, gaps_count=0
        ),
        generated_at="2026-12-11 20:30:00",
        detail_csv_path="全量明细_20261211.csv",
        attachments=(
            Attachment(name="筛选报告", path="x.csv", byte_count=1, md5="0" * 32),
        ),
        self_check={"balance": "OK", "funnel": "OK", "copies_md5": "OK"},
        skip_flag=None,
        mail_note="",
    )


def _monitor(
    code: str,
    line_cents: int,
    line_type: str,
    trigger_status: str = "未触发",
) -> MonitorLine:
    """构造一行条件监控。

    功能：给渲染用例提供有内容的监控行。
    参数：
        code: 代码。
        line_cents: 监控线（分）。
        line_type: 线型。
        trigger_status: 触发状态（2026-12-31 裁定 #4 起逐线分行，必填列）。
    返回：
        MonitorLine 实例。
    异常：无。
    副作用：无。
    """
    return MonitorLine(
        code=code,
        name="测试股",
        side="卖出",
        line_cents=line_cents,
        line_type=line_type,
        five_line_cents=line_cents - 300,
        qty=1000,
        trigger_rule="甲：连续 3 日收盘低于线→次日开盘卖；乙：盘中触及 5% 线按该价卖（跳空按开盘价）",
        trigger_status=trigger_status,
    )


def test_brief_section_titles_unchanged() -> None:
    """D-11：十节标题逐字不变（长度仍 10）。

    功能：`BRIEF_SECTION_TITLES` 与契约十节逐字比对，多一节少一节或文案变了即红。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    assert len(BRIEF_SECTION_TITLES) == 10
    assert BRIEF_SECTION_TITLES == EXPECTED_SECTION_TITLES


def test_monitor_section_present_with_rows() -> None:
    """D-10：有监控行时，第四段内出现子段标题与监控表内容。

    功能：渲染全文必须含「**条件监控（次日）**」，且表格含代码/线型/触发规则行。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    accounts = (
        _account(
            "rightlong", "右侧长期持有交易员", (_monitor("600941", 10220, "吊灯"),)
        ),
        _account("leftlong", "左侧长期持有交易员", ()),
        _account("right", "右侧交易员", ()),
    )
    text = render_brief(_model(accounts))
    assert EXPECTED_MONITOR_TITLE in text
    assert (
        "| 代码 | 名称 | 监控线 | 线型 | 5% 线 | 数量 | 触发状态 | 触发规则 |" in text
    )
    assert "| 未触发 |" in text
    assert "| 600941 | 测试股 |" in text
    assert "吊灯" in text


def test_monitor_section_empty_account_writes_wu() -> None:
    """D-10：空账户的监控子段写「无」，不写占位行。

    功能：三个账户全无监控时，子段标题仍出现（第四段内），但其后紧跟「无」；
        不出现监控表头。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    accounts = (
        _account("rightlong", "右侧长期持有交易员", ()),
        _account("leftlong", "左侧长期持有交易员", ()),
        _account("right", "右侧交易员", ()),
    )
    text = render_brief(_model(accounts))
    assert text.count(EXPECTED_MONITOR_TITLE) == 3
    assert (
        "| 代码 | 名称 | 监控线 | 线型 | 5% 线 | 数量 | 触发状态 | 触发规则 |"
        not in text
    )
    # 每个子段标题后紧跟「无」（中间只隔一个空行）
    for i in range(3):
        pos = text.find(EXPECTED_MONITOR_TITLE)
        assert text[pos + len(EXPECTED_MONITOR_TITLE) :].lstrip("\n").startswith("无")
        text = text[pos + len(EXPECTED_MONITOR_TITLE) :]


def test_monitors_table_direct_empty_returns_wu() -> None:
    """`_monitors_table` 空账户直接返回「无」（反向对照：有行返回表头）。

    功能：直接测渲染函数，绕开 ReportModel 构造，空/有行两组对照。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    empty = _account("right", "右侧交易员", ())
    assert brief_mod._monitors_table(empty) == "无"
    with_row = _account("right", "右侧交易员", (_monitor("600930", 424, "止损价"),))
    table = brief_mod._monitors_table(with_row)
    assert table.startswith(
        "| 代码 | 名称 | 监控线 | 线型 | 5% 线 | 数量 | 触发状态 | 触发规则 |"
    )
    assert "| 600930 | 测试股 |" in table


def test_ten_section_titles_all_present_in_render() -> None:
    """D-11：渲染全文十节标题齐全（不只常量对，渲染也要用）。

    功能：逐节在 `render_brief` 输出里出现，防「常量对但渲染漏一节」。
    参数：无。
    返回：无。
    异常：AssertionError。
    副作用：无。
    """
    accounts = (
        _account("rightlong", "右侧长期持有交易员", ()),
        _account("leftlong", "左侧长期持有交易员", ()),
        _account("right", "右侧交易员", ()),
    )
    text = render_brief(_model(accounts))
    for title in EXPECTED_SECTION_TITLES:
        assert f"## {title}" in text, f"简报缺节：{title}"
