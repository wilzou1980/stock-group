"""复盘简报 md 的十节渲染。

功能：
    `render_brief()` 按 `csv-contracts.md:188` 的十节标题逐节拼接简报 md。
    十节顺序固定、标题逐字取自常量 `BRIEF_SECTION_TITLES`——顺序变了或漏一节，
    `cli/report_run.py` 的十节齐备自检就会失败，不会悄悄出一份缺节的简报。

    渲染层不许有任何算式：本文件只做 f-string 与列表拼接，一切数字都来自
    `ReportModel` 的字段（`plan.md:197`）。遇到该有值却没有的字段，写 `—` 或「未知」，
    **绝不补一个看起来正常的数**。

    结构 `Attachment` / `ReportModel` 定义在 `report/model.py`，不在本文件——
    三个渲染出口（简报 / 微信 / 邮件）共用同一个 `ReportModel` 实例，
    定义留在渲染层就会变成「谁先 import 谁定义」的循环依赖。

参数：无（模块级只有常量与纯函数）。
返回：无（无模块级状态）。
异常：
    `ValueError`: 账户数量不是 3、或产物清单为空时抛出（一份没有附件的简报不该出）。
副作用：无（不读盘、不写盘、不连库）。

依据：`contracts/csv-contracts.md:186-193`（十节标题与四份产物结构）、
      `contracts/cli-contracts.md` 命令 8 与 §8.1、`plan.md:197/212`。
"""

from __future__ import annotations

from stockgroup.report.brief_sections import (
    SECTION_PREFIX,
    _section_attachments,
    _section_closing,
    _section_data,
    _section_pending,
    _section_review,
)
from stockgroup.report.model import (
    BRIEF_SECTION_TITLES,
    AccountSummary,
    Attachment,
    ReportModel,
)
from stockgroup.report.text import close_price_text, price_text, ratio_text, yuan_text

# 表格里「无值」的占位符，与 `text.EMPTY_PLACEHOLDER` 同字符，避免同一个字段
# 在持仓表写 `—`、在挂单表写「无」的两套写法
DASH: str = "\u2014"


def render_brief(model: ReportModel) -> str:
    """把 `ReportModel` 渲染成简报 md 全文（十节齐备）。

    功能：按固定顺序拼十节，节与节之间空一行、每节前加 `## ` 前缀。
        十节标题全部来自 `BRIEF_SECTION_TITLES`，本函数只负责把每节的正文接上。

    参数：
        model: 报告输入。

    返回：md 全文，以换行结尾。

    异常：
        `ValueError`: 账户不是 3 位、或附件清单为空时抛出。

    副作用：无。
    """
    if len(model.accounts) != 3:
        raise ValueError(f"简报需要 3 位交易员，收到 {len(model.accounts)} 位")
    if not model.attachments:
        raise ValueError("附件清单为空：简报第八节无从渲染，不得出无附件的简报")

    blocks = [
        _header(model),
        _section_conclusions(model),
        _section_accounts(model),
        _section_team(model),
        _section_orders(model),
        _section_screen(model),
        _section_data(model),
        _section_pending(model),
        _section_attachments(model),
        _section_review(model),
        _section_closing(model),
    ]
    return "\n\n".join(blocks).rstrip("\n") + "\n"


def _header(model: ReportModel) -> str:
    """渲染简报头部（标题 + 四行元信息）。

    功能：头部不占十节编号，但它是简报的第一块，缺了看不出是哪天的账。

    参数：
        model: 报告输入。

    返回：头部 md 文本。

    异常：无。
    副作用：无。
    """
    meta = model.data_meta
    last_day = meta.last_day if meta.last_day is not None else "未知"
    stocks = f"{meta.stocks:,}" if meta.stocks is not None else "未知"
    fail = "未知" if meta.fail is None else str(meta.fail)
    mismatch = "未知" if meta.mismatch is None else str(meta.mismatch)
    gaps = "未知" if meta.gaps_count is None else str(meta.gaps_count)
    lines = [
        f"# 股票投资组 · 盘后复盘简报 · {model.as_of}（{model.weekday_text}）",
        "",
        f"> 生成：程序（`report` 命令）｜{model.generated_at}",
        (
            f"> 数据：`trade_data` last_day {last_day}（{stocks} 只、fail {fail}、mismatch {mismatch}）；"
            f"`data_hub` 当日份 gaps {gaps} 条"
        ),
        f"> 明细：{model.detail_csv_path}",
    ]
    return "\n".join(lines)


def _section_conclusions(model: ReportModel) -> str:
    """渲染第一节「当日结论」。

    功能：结论条目全部由已有字段推出，不手写、不引用外部文本。条目的取舍是
        「团队总账 → 成交 → 筛选 → 右交漏斗」四类，每条都带具体数字，
        空话式结论（如「市场分化」）不写。

    参数：
        model: 报告输入。

    返回：第一节 md 文本。

    异常：无。
    副作用：无。
    """
    team = model.team
    trade_total = sum(len(item.trades) for item in model.accounts)
    order_total = sum(len(item.orders) for item in model.accounts)
    main = model.screen.main
    east = model.screen.east
    day_pct = ratio_text(team.profit_day_pct)
    cum_pct = ratio_text(team.profit_cum_pct)
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[0]}",
        "",
        (
            f"1. **团队总资产 {yuan_text(team.total_asset_cents)} 元**，"
            f"总盈亏 **{yuan_text(team.profit_cum_cents, signed=True)} 元"
            f"（{cum_pct}%，对 {yuan_text(team.principal_cents)} 元本金）**，"
            f"当日 **{yuan_text(team.profit_day_cents, signed=True)} 元（{day_pct}%）**。"
        ),
        (
            f"2. 三账户持仓 **{team.holding_count} 只**、"
            f"仓位 **{ratio_text(team.position_ratio, with_sign_digit=False)}%**、"
            f"可用资金合计 **{yuan_text(team.cash_cents)} 元**。"
        ),
        f"3. 今日成交 **{trade_total} 笔**，次日挂单 **{order_total} 笔**。",
        (
            f"4. 筛选（主口径）：A **{main.tier_a}** / B **{main.tier_b}** / C **{main.tier_c}** / "
            f"D **{main.tier_d}** = **{main.total}**，对照池 **{main.pool}**"
            f"（{'自洽' if main.total == main.pool else '不自洽，需查'}）。"
        ),
        (
            f"5. 筛选（第二套全东财口径）：A {east.tier_a} / B {east.tier_b} / C {east.tier_c} / "
            f"D {east.tier_d} = {east.total}，对照池 {east.pool}"
            f"（{'自洽' if east.total == east.pool else '不自洽，需查'}）。两套口径不可跨日混比。"
        ),
        (
            f"6. 右交漏斗：资格 **{model.funnel.qual}** 只 → 形态池 **{model.funnel.graded}** 只，"
            f"未确认突破 **{model.funnel.no_break}** 只。"
        ),
    ]
    return "\n".join(lines)


def _section_accounts(model: ReportModel) -> str:
    """渲染第二节「逐人四段」。

    功能：三位交易员各四段——总结、今日交易、持仓、次日计划。顺序固定
        `rightlong` / `leftlong` / `right`，与 `config.ACCOUNT_IDS` 一致。

    参数：
        model: 报告输入。

    返回：第二节 md 文本。

    异常：无。
    副作用：无。
    """
    blocks = [f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[1]}"]
    for index, account in enumerate(model.accounts, start=1):
        blocks.append(_render_account(model, account, index))
    return "\n\n".join(blocks)


def _render_account(model: ReportModel, account: AccountSummary, index: int) -> str:
    """渲染单个交易员的四段。

    功能：四段的标题固定为「第一段 · 总结」到「第四段 · 次日交易计划」，
        与既有 410 行简报的写法一致，便于人工逐日对照。

    参数：
        model: 报告输入（取报告日用于计划标题）。
        account: 该交易员摘要。
        index: 序号（1~3），只用于段标题。

    返回：该交易员的 md 文本块。

    异常：无。
    副作用：无。
    """
    head = f"### 2.{index} {account.trader_name}"
    summary = [
        (
            f"**第一段 · 总结**：可用资金 {yuan_text(account.cash_cents)}｜"
            f"持仓市值 {yuan_text(account.market_value_cents)}｜"
            f"**总资产 {yuan_text(account.total_asset_cents)}**｜"
            f"**总盈亏 {yuan_text(account.profit_cum_cents, signed=True)}"
            f"（{ratio_text(account.profit_cum_pct)}%）**｜"
            f"当日 **{yuan_text(account.profit_day_cents, signed=True)}"
            f"（{ratio_text(account.profit_day_pct)}%）**｜"
            f"仓位 {ratio_text(account.position_ratio, with_sign_digit=False)}%｜"
            f"持仓 {len(account.holdings)}/3｜候选 {account.candidate_count} 只。"
        ),
        *(
            [f"**选股说明**：{account.leftlong_gate_note}"]
            if account.leftlong_gate_note
            else []
        ),
        "",
        "**第二段 · 今日交易**",
        "",
        _trades_table(account),
        "",
        "**第三段 · 持仓**",
        "",
        _holdings_table(account),
        "",
        f"**第四段 · 次日交易计划（{model.as_of} 之后首个交易日）**",
        "",
        _orders_table(account),
        "",
        "**条件监控（次日）**",
        "",
        _monitors_table(account),
    ]
    return "\n".join([head, "", *summary])


def _trades_table(account: AccountSummary) -> str:
    """渲染某个交易员的今日成交表。

    功能：无成交时渲染一行「今日无交易」而不是删掉整张表——表头在，
        读者才知道「查过了、是零」，而不是「漏了这一节」。

    参数：
        account: 该交易员摘要。

    返回：md 表格文本。

    异常：无。
    副作用：无。
    """
    head = (
        "| 操作类型 | 名称(代码) | 方向 | 数量 | 成交价 | 手续费 | 印花税 | 原因 |\n"
        "|---|---|---|---:|---:|---:|---:|---|"
    )
    if not account.trades:
        return head + "\n| " + " | ".join([DASH] * 8) + " |"
    rows = []
    for item in account.trades:
        rows.append(
            f"| {item.op_type} | {item.name}({item.code}) | {item.side} | {item.qty:,} | "
            f"{close_price_text(item.price_cents)} | {yuan_text(item.fee_cents)} | "
            f"{yuan_text(item.tax_cents)} | {item.reason or DASH} |"
        )
    return head + "\n" + "\n".join(rows)


def _holdings_table(account: AccountSummary) -> str:
    """渲染某个交易员的持仓表。

    功能：空仓时写一行「空仓」并说明「无持仓 → 无止损价可算」，
        避免读者把空白当成漏写（既有简报明确写过这句话）。

    参数：
        account: 该交易员摘要。

    返回：md 表格文本。

    异常：无。
    副作用：无。
    """
    if not account.holdings:
        return (
            "本日收盘空仓。无持仓 → 无止损价、无颈线、无吊灯线可算，"
            "「距有效防线」一列本日为空仓日的必然结果、不是漏写。"
        )
    head = (
        "| 类型 | 名称(代码) | 含费成本 | 数量 | 持仓市值 | 收盘价 | 止损价 |\n"
        "|---|---|---:|---:|---:|---:|---:|"
    )
    rows = []
    for item in account.holdings:
        rows.append(
            f"| 持有 | {item.name}({item.code}) | {price_text(item.cost_px_cents)} | "
            f"{item.qty:,} | "
            f"{yuan_text(item.market_value_cents) if item.market_value_cents is not None else DASH} | "
            f"{close_price_text(item.last_cents)} | {price_text(item.stop_price_cents)} |"
        )
    total_value = sum(
        item.market_value_cents
        for item in account.holdings
        if item.market_value_cents is not None
    )
    total_qty = sum(item.qty for item in account.holdings)
    rows.append(
        f"| **合计** | **{len(account.holdings)} 只** | {DASH} | **{total_qty:,}** | "
        f"**{yuan_text(total_value)}** | {DASH} | {DASH} |"
    )
    return head + "\n" + "\n".join(rows)


def _orders_table(account: AccountSummary) -> str:
    """渲染某个交易员的次日挂单表。

    功能：`price_cents` 为 `None` 时写「开盘市价」，**不写 0.00**——0.00 是真实价格，
        在这张表里会让读者以为挂了一个价格为 0 的卖单。

    参数：
        account: 该交易员摘要。

    返回：md 表格文本。

    异常：无。
    副作用：无。
    """
    if not account.orders:
        return "**合计挂单 0 笔**。无挂单：本日无可执行标的，空仓无持仓线需更新。"
    head = (
        "| 方向 | 代码 | 名称 | 挂单价 | 数量 | 触发条件 | 清仓原因 |\n"
        "|---|---|---|---:|---:|---|---|"
    )
    rows = []
    for item in account.orders:
        price = "开盘市价" if item.price_cents is None else price_text(item.price_cents)
        deferred = "（顺延）" if item.deferred else ""
        qty = f"{item.qty:,}" if item.qty > 0 else DASH
        name = item.name or DASH
        rows.append(
            f"| {item.side}（{item.op_type}）{deferred} | {item.code} | {name} | {price} | "
            f"{qty} | {item.reason or item.source} | {item.close_reason or DASH} |"
        )
    return head + "\n" + "\n".join(rows)


def _monitors_table(account: AccountSummary) -> str:
    """渲染某个交易员的次日条件监控表（第四段内的子段）。

    功能：空账户只写「无」二字（不写占位行，契约 §2.9「两段都为空必须如实为空」）；
        有行时逐列取自 `AccountSummary.monitors`，不做任何算式。

    参数：
        account: 该交易员摘要。

    返回：md 表格文本，或「无」。

    异常：无。
    副作用：无。
    """
    if not account.monitors:
        return "无"
    head = (
        "| 代码 | 名称 | 监控线 | 线型 | 5% 线 | 数量 | 触发状态 | 触发规则 |\n"
        "|---|---|---:|---|---:|---:|---|---|"
    )
    rows = []
    for item in account.monitors:
        rows.append(
            f"| {item.code} | {item.name or DASH} | {price_text(item.line_cents)} | "
            f"{item.line_type} | {price_text(item.five_line_cents)} | {item.qty:,} | "
            f"{item.trigger_status} | {item.trigger_rule} |"
        )
    return head + "\n" + "\n".join(rows)


def _section_team(model: ReportModel) -> str:
    """渲染第三节「团队合计」。

    功能：一张四列汇总表（三位交易员 + 合计），十个行项目。
        「当日收益率」分母说明单独一段列出，因为这是最常被误读的口径。

    参数：
        model: 报告输入。

    返回：第三节 md 文本。

    异常：无。
    副作用：无。
    """
    team = model.team
    head = (
        "| 项目 | "
        + " | ".join(item.trader_name for item in model.accounts)
        + " | **团队合计** |\n"
        "|---|" + "---:|" * len(model.accounts) + "---:|"
    )

    def row(label: str, values: list[str], total: str) -> str:
        """拼一行汇总表。

        功能：把三个账户的值与合计拼成一行，合计加粗。

        参数：
            label: 行名。
            values: 三位交易员的显示值。
            total: 合计列显示值。

        返回：一行 md 表格文本。

        异常：无。
        副作用：无。
        """
        return f"| {label} | " + " | ".join(values) + f" | **{total}** |"

    rows = [
        row(
            "可用资金",
            [yuan_text(a.cash_cents) for a in model.accounts],
            yuan_text(team.cash_cents),
        ),
        row(
            "持仓市值",
            [yuan_text(a.market_value_cents) for a in model.accounts],
            yuan_text(team.market_value_cents),
        ),
        row(
            "**总资产**",
            [f"**{yuan_text(a.total_asset_cents)}**" for a in model.accounts],
            yuan_text(team.total_asset_cents),
        ),
        row(
            "**总盈亏**",
            [
                f"**{yuan_text(a.profit_cum_cents, signed=True)}（{ratio_text(a.profit_cum_pct)}%）**"
                for a in model.accounts
            ],
            f"{yuan_text(team.profit_cum_cents, signed=True)}（{ratio_text(team.profit_cum_pct)}%）",
        ),
        row(
            "当日盈亏",
            [yuan_text(a.profit_day_cents, signed=True) for a in model.accounts],
            yuan_text(team.profit_day_cents, signed=True),
        ),
        row(
            "当日收益率",
            [f"{ratio_text(a.profit_day_pct)}%" for a in model.accounts],
            f"{ratio_text(team.profit_day_pct)}%",
        ),
        row(
            "仓位",
            [
                f"{ratio_text(a.position_ratio, with_sign_digit=False)}%"
                for a in model.accounts
            ],
            f"{ratio_text(team.position_ratio, with_sign_digit=False)}%",
        ),
        row(
            "持仓只数",
            [f"{len(a.holdings)}/3" for a in model.accounts],
            f"{team.holding_count} 只",
        ),
    ]
    prev_note = (
        f"团队当日收益率分母为前一交易日团队总资产 **{yuan_text(team.prev_total_cents)} 元**，"
        "不是当日总资产"
        if team.prev_total_cents is not None
        else "团队当日收益率分母**不可得**（任一账户缺前一日总资产）：当日收益率已按 0 写，未用其余账户凑分母"
    )
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[2]}",
        "",
        head,
        *rows,
        "",
        (
            f"> 口径说明：累计收益率分母恒为三份本金之和 "
            f"**{yuan_text(team.principal_cents)} 元**（三账户各 20 万）；"
            f"{prev_note}。"
        ),
    ]
    return "\n".join(lines)


def _section_orders(model: ReportModel) -> str:
    """渲染第四节「次日交易计划汇总」。

    功能：把三位交易员的挂单合成一张表，末尾给买卖笔数合计。

    参数：
        model: 报告输入。

    返回：第四节 md 文本。

    异常：无。
    副作用：无。
    """
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[3]}",
        "",
        "| 交易员 | 方向 | 代码 | 价格 | 说明 |",
        "|---|---|---|---:|---|",
    ]
    sell_count = 0
    buy_count = 0
    for account in model.accounts:
        if not account.orders:
            lines.append(f"| {account.trader_name} | {DASH} | {DASH} | 0 笔 | 无挂单 |")
            continue
        for item in account.orders:
            price = (
                "开盘市价" if item.price_cents is None else price_text(item.price_cents)
            )
            lines.append(
                f"| {account.trader_name} | {item.side}（{item.op_type}） | {item.code} | {price} | "
                f"{item.reason or item.source} |"
            )
            if item.side == "卖出":
                sell_count += 1
            else:
                buy_count += 1
    lines.append("")
    lines.append(f"**合计：卖出 {sell_count} 笔、买入 {buy_count} 笔。**")
    return "\n".join(lines)


def _section_screen(model: ReportModel) -> str:
    """渲染第五节「筛选摘要」。

    功能：只写池与分档、M1 三段口径、两套口径对照。**明细行不进简报**——
        明细已在 `全量明细_<d>.csv`，简报复写一遍会让两处慢慢不一致。

    参数：
        model: 报告输入。

    返回：第五节 md 文本。

    异常：无。
    副作用：无。
    """
    screen = model.screen
    main = screen.main
    east = screen.east
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[4]}",
        "",
        f"- 可交易池（对照池）**{main.pool}** 只，逐只全判、不缩分母。",
        (
            f"- 主口径：A **{main.tier_a}** / B {main.tier_b} / C {main.tier_c} / D {main.tier_d} "
            f"= {main.total}（{'与池一致' if main.total == main.pool else '与池不一致，需查'}）"
        ),
        (
            f"- 第二套全东财 20 日口径：A {east.tier_a} / B {east.tier_b} / C {east.tier_c} / "
            f"D {east.tier_d} = {east.total}"
            f"（{'与池一致' if east.total == east.pool else '与池不一致，需查'}）"
        ),
        (
            f"- `m1_mode`：full **{screen.m1_mode_full}** / lite **{screen.m1_mode_lite}** / "
            f"none **{screen.m1_mode_none}**；板块无法归类 **{screen.board_other}** 只。"
        ),
        f"- 明细产物：{model.detail_csv_path}",
        "",
        (
            "> 两套口径各自独立成立，**不可跨口径拼接、不可跨日比较**"
            "（`cli-contracts.md:1414`：口径切换那天的档位变化反映口径，不反映市场）。"
        ),
    ]
    return "\n".join(lines)


# 本模块对外导出的名字
__all__ = [
    "Attachment",
    "ReportModel",
    "render_brief",
]
