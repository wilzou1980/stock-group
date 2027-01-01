"""报告中间结构的装配与自检：把上游载荷装成 `ReportModel` 的各子结构。

功能：
    四个 `build_*` 装配函数（账户 / 团队 / 筛选 / 漏斗）与三条自检判据
    （`check_team_balance` / `check_funnel` / `self_check_text`）。

    三条自检判据里有两条在这里：`check_team_balance()` 校验三账户与团队的两条资产
    等式，`check_funnel()` 校验右交漏斗逐级相减归零。第三条 `copies_md5` 要读文件算
    摘要，属 IO，落在 `cli/report_run.py`。

    与 `report/model.py` 的分工：那边只放九个 dataclass 与四个取数原语（纯类型层），
    这边放「把字典变成结构」的装配逻辑与「结构对不对」的判据。
    拆开是为了守 Q-23 的 600 行上限，不是为了分层好看。

参数：无（模块级只定义纯函数）。
返回：无（无模块级状态）。
异常：
    `TypeError`: 金额字段类型不对（`bool` / `float` / `str` 一律不放行）。
    `ValueError`: 载荷缺必需键、账户名与配置不符、或求和的账户数不是 3 时抛出。
副作用：无（本模块不读写任何外部资源）。

依据：`contracts/cli-contracts.md` 命令 8 与 §8.1 职责表、
      `plan.md:197/212`、`spec.md` FR-135/FR-155（三项自检）。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.report.model import (
    PERCENT_BASE,
    RATIO_STEP,
    AccountSummary,
    FunnelStat,
    HoldingLine,
    MonitorLine,
    OrderLine,
    ScreenSummary,
    TeamSummary,
    TierCounts,
    TradeLine,
    as_int,
    ratio_from_payload,
)


def build_account(
    payload: dict[str, Any], prev_total_cents: int | None
) -> AccountSummary:
    """把一个 `trader` 载荷装配成 `AccountSummary`。

    功能：逐字段取值并做类型检查；仓位与收益率全部由本结构派生，不在载荷里另取。
        `trader_name` 按 `config.ACCOUNT_TRADER_NAMES` 核对——账户名对不上说明库里的
        `account` 行被改过，报告不该照抄。

    参数：
        payload: `cli/trader_run.build_payload()` 的返回值。
        prev_total_cents: 该账户前一交易日总资产（分）；首日为 `None`。

    返回：装配好的账户摘要。

    异常：
        `ValueError`: 缺键，或载荷里的中文名与配置不符。
        `TypeError`: 金额字段类型不对。

    副作用：无。
    """
    trader_id = str(payload["trader_id"])
    expected_name = config.ACCOUNT_TRADER_NAMES.get(trader_id, "")
    actual_name = str(payload["trader"])
    if expected_name and expected_name != actual_name:
        raise ValueError(
            f"账户 {trader_id} 的中文名不符：配置为 {expected_name}，载荷为 {actual_name}"
        )

    holdings = tuple(
        HoldingLine(
            code=str(item["code"]),
            name=str(item["name"]),
            qty=as_int(item["qty"], "holdings.qty"),
            cost_px_cents=as_int(item["cost_px_cents"], "holdings.cost_px_cents"),
            last_cents=(
                None
                if item["last_cents"] is None
                else as_int(item["last_cents"], "holdings.last_cents")
            ),
            market_value_cents=(
                None
                if item["market_value_cents"] is None
                else as_int(item["market_value_cents"], "holdings.market_value_cents")
            ),
            stop_price_cents=as_int(
                item["stop_price_cents"], "holdings.stop_price_cents"
            ),
        )
        for item in payload["holdings"]
    )
    orders = tuple(
        OrderLine(
            code=str(item["code"]),
            name=str(item.get("name") or ""),
            qty=as_int(item.get("qty", 0), "orders.qty"),
            side=str(item["side"]),
            source=str(item["source"]),
            op_type=str(item["op_type"]),
            price_cents=(
                None
                if item["price_cents"] is None
                else as_int(item["price_cents"], "orders.price_cents")
            ),
            deferred=bool(item["deferred"]),
            close_reason=str(item.get("close_reason") or ""),
            reason=str(item.get("reason") or ""),
        )
        for item in payload["orders"]
    )
    monitors = tuple(
        MonitorLine(
            code=str(item["code"]),
            name=str(item.get("name") or ""),
            side=str(item["side"]),
            line_cents=as_int(item["line_cents"], "monitors.line_cents"),
            line_type=str(item["line_type"]),
            five_line_cents=as_int(item["five_line_cents"], "monitors.five_line_cents"),
            qty=as_int(item["qty"], "monitors.qty"),
            trigger_rule=str(item["trigger_rule"]),
            trigger_status=str(item["trigger_status"]),
        )
        for item in payload.get("monitors", [])
    )
    trades = tuple(
        TradeLine(
            code=str(item["code"]),
            name=str(item["name"]),
            side=str(item["side"]),
            qty=as_int(item["qty"], "trades.qty"),
            price_cents=as_int(item["price_cents"], "trades.price_cents"),
            fee_cents=as_int(item["fee_cents"], "trades.fee_cents"),
            tax_cents=as_int(item["tax_cents"], "trades.tax_cents"),
            op_type=str(item["op_type"]),
            reason=str(item.get("reason") or ""),
        )
        for item in payload["trades"]
    )
    return AccountSummary(
        trader_id=trader_id,
        trader_name=actual_name,
        total_asset_cents=as_int(payload["total_asset_cents"], "total_asset_cents"),
        principal_cents=as_int(payload["principal_cents"], "principal_cents"),
        profit_cum_cents=as_int(payload["profit_cum_cents"], "profit_cum_cents"),
        profit_cum_pct=ratio_from_payload(payload["profit_cum_pct"], "profit_cum_pct"),
        profit_day_cents=as_int(payload["profit_day_cents"], "profit_day_cents"),
        profit_day_pct=ratio_from_payload(payload["profit_day_pct"], "profit_day_pct"),
        cash_cents=as_int(payload["cash_cents"], "cash_cents"),
        market_value_cents=as_int(payload["market_value_cents"], "market_value_cents"),
        prev_total_cents=prev_total_cents,
        holdings=holdings,
        orders=orders,
        monitors=monitors,
        trades=trades,
        candidate_count=as_int(payload["candidate_count"], "candidate_count"),
        leftlong_gate_note=str(payload.get("leftlong_gate_note") or ""),
    )


def build_team(accounts: tuple[AccountSummary, ...]) -> TeamSummary:
    """把三个账户汇总成 `TeamSummary`。

    功能：逐列求和，另算两个比率。**当日收益率的分母是前一交易日团队总资产**：
        只有三个账户都拿得到前值时才成立；任一缺失就把整列 `prev_total_cents` 置
        `None` 并令当日收益率为 0——缺一个数的分母不能拿其余两个凑。

    参数：
        accounts: 三个账户摘要。

    返回：团队合计。

    异常：
        `ValueError`: 账户数量不是 3，或三份本金之和非正时抛出。

    副作用：无。
    """
    if len(accounts) != 3:
        raise ValueError(f"团队合计需要 3 个账户，收到 {len(accounts)} 个")
    principal = sum(item.principal_cents for item in accounts)
    if principal <= 0:
        raise ValueError(f"三份本金之和必须为正，实得 {principal} 分")

    prev_values = [item.prev_total_cents for item in accounts]
    team_prev = (
        None
        if any(value is None for value in prev_values)
        else sum(int(value) for value in prev_values if value is not None)
    )
    total_asset = sum(item.total_asset_cents for item in accounts)
    profit_day = sum(item.profit_day_cents for item in accounts)
    # 累计收益率分母恒为三份本金之和，不随总资产漂移（与 ledger.cumulative_return_pct 同口径）
    cum_pct = (
        (Decimal(total_asset) / Decimal(principal) - Decimal(1)) * PERCENT_BASE
    ).quantize(RATIO_STEP, rounding=ROUND_HALF_UP)
    if team_prev is None or team_prev <= 0:
        day_pct = Decimal(0).quantize(RATIO_STEP)
    else:
        day_pct = (Decimal(profit_day) / Decimal(team_prev) * PERCENT_BASE).quantize(
            RATIO_STEP, rounding=ROUND_HALF_UP
        )

    return TeamSummary(
        total_asset_cents=total_asset,
        cash_cents=sum(item.cash_cents for item in accounts),
        market_value_cents=sum(item.market_value_cents for item in accounts),
        profit_cum_cents=sum(item.profit_cum_cents for item in accounts),
        profit_cum_pct=cum_pct,
        profit_day_cents=profit_day,
        profit_day_pct=day_pct,
        prev_total_cents=team_prev,
        principal_cents=principal,
        holding_count=sum(len(item.holdings) for item in accounts),
    )


def holding_pnl(item: HoldingLine) -> tuple[int | None, Decimal]:
    """算一只持仓的浮动盈亏与收益率（含费成本口径）。

    功能：这是报告层唯一一处浮盈亏算式。之所以放在装配层而不是渲染层，是因为
        简报与微信两个出口都要这个数——各算一遍必然出现两套口径（`plan.md:197`）。

        成本取 `cost_px_cents`（**已含费**），不是成交价；市值取
        `qty × last_cents`。无收盘价时返回 `(None, 0)`——**不返回 0 元**，
        没有价就没有浮盈亏，补 0 是编数。

    参数：
        item: 持仓行。

    返回：
        `(浮盈亏分, 收益率百分点)`。无收盘价时返回 `(None, Decimal(0))`。

    异常：无。
    副作用：无。
    """
    if item.last_cents is None:
        return None, Decimal(0)
    market_cents = item.qty * item.last_cents
    cost_cents = item.qty * item.cost_px_cents
    profit_cents = market_cents - cost_cents
    if cost_cents <= 0:
        # 成本非正说明持仓数据被改坏；收益率无意义，只给盈亏金额
        return profit_cents, Decimal(0)
    pct = (Decimal(profit_cents) / Decimal(cost_cents) * PERCENT_BASE).quantize(
        RATIO_STEP, rounding=ROUND_HALF_UP
    )
    return profit_cents, pct


def build_screen(payload: dict[str, Any]) -> ScreenSummary:
    """把 `screen_<d>.json` 的内容装配成 `ScreenSummary`。

    功能：两套口径的四档分别取、不合并（合并即重演跨口径混用，
        `cli-contracts.md:1414` 原文）。`total == pool` 的一致性由装配层校验。

    参数：
        payload: `screen_<d>.json` 反序列化后的字典。

    返回：筛选摘录。

    异常：
        `ValueError`: 缺键。
        `TypeError`: 档位只数不是整数。

    副作用：无。
    """
    pool = as_int(payload["pool"], "screen.pool")
    main = payload["main"]
    east = payload["east"]
    m1_mode = payload["m1_mode"]
    return ScreenSummary(
        main=TierCounts(
            tier_a=as_int(main["A"], "screen.main.A"),
            tier_b=as_int(main["B"], "screen.main.B"),
            tier_c=as_int(main["C"], "screen.main.C"),
            tier_d=as_int(main["D"], "screen.main.D"),
            pool=pool,
        ),
        east=TierCounts(
            tier_a=as_int(east["A"], "screen.east.A"),
            tier_b=as_int(east["B"], "screen.east.B"),
            tier_c=as_int(east["C"], "screen.east.C"),
            tier_d=as_int(east["D"], "screen.east.D"),
            pool=pool,
        ),
        m1_mode_full=as_int(m1_mode["full"], "screen.m1_mode.full"),
        m1_mode_lite=as_int(m1_mode["lite"], "screen.m1_mode.lite"),
        m1_mode_none=as_int(m1_mode["none"], "screen.m1_mode.none"),
        board_other=as_int(payload.get("board_other", 0), "screen.board_other"),
    )


def build_funnel(stat: dict[str, int]) -> FunnelStat:
    """把右交漏斗统计装配成 `FunnelStat`。

    功能：只取闭合判据要用的几个键。`total` 是**剔 ST 与退市整理后**的池
        （不是全池 4,606），这一点在 `trader-contracts.md:882` 有专门警告。

    参数：
        stat: `scan_shape_pool()` 返回的统计字典。

    返回：漏斗统计。

    异常：
        `ValueError`: 缺键时抛出（缺键说明上游改了键名，不能默默按 0 算）。
        `TypeError`: 计数不是整数。

    副作用：无。
    """
    return FunnelStat(
        total=as_int(stat["total"], "funnel.total"),
        qual=as_int(stat["qual"], "funnel.qual"),
        no_data=as_int(stat["no_data"], "funnel.no_data"),
        too_short=as_int(stat["too_short"], "funnel.too_short"),
        pool_out=as_int(stat["pool_out"], "funnel.pool_out"),
        no_shape=as_int(stat["no_shape"], "funnel.no_shape"),
        graded=as_int(stat["graded"], "funnel.graded"),
        no_break=as_int(stat["no_break"], "funnel.no_break"),
    )


def check_team_balance(
    accounts: tuple[AccountSummary, ...], team: TeamSummary
) -> str | None:
    """自检项 `team_balance`：三账户与团队的两条资产等式是否成立。

    功能：逐账户校验 `总资产 == 现金 + 市值`（式①），再校验团队
        `总资产合计 == 现金合计 + 市值合计`。团队那一条不是前三条的推论：
        三个账户各自平而合计不平，只可能是求和时漏了某个账户。

        返回 `None` 表示通过；返回字符串表示失败原因（**不是布尔**）——
        这样 `self_check` 的取值天然满足「`OK` 或失败原因」的契约要求。

    参数：
        accounts: 三个账户摘要。
        team: 团队合计。

    返回：通过返回 `None`，失败返回中文原因。

    异常：无。
    副作用：无。
    """
    for item in accounts:
        left = item.total_asset_cents
        right = item.cash_cents + item.market_value_cents
        if left != right:
            return f"{item.trader_name} 式①不平：总资产 {left} ≠ 现金+市值 {right}（差 {left - right} 分）"
    team_left = team.total_asset_cents
    team_right = team.cash_cents + team.market_value_cents
    if team_left != team_right:
        return (
            f"团队式①不平：总资产 {team_left} ≠ 现金+市值 {team_right}"
            f"（差 {team_left - team_right} 分）"
        )
    return None


def check_funnel(funnel: FunnelStat) -> str | None:
    """自检项 `funnel`：右交漏斗逐级相减是否归零。

    功能：判据是 `qual − no_data − too_short − pool_out − no_shape == graded`。
        **`no_break` 不进这个式子**——它是「有多少只确认了突破」的诊断计数，
        当成减项会把形态池减成 0（`trader-contracts.md:750`、`:892`）。

    参数：
        funnel: 漏斗统计。

    返回：通过返回 `None`，失败返回中文原因（含逐项数字，便于直接定位）。

    异常：无。
    副作用：无。
    """
    left = (
        funnel.qual
        - funnel.no_data
        - funnel.too_short
        - funnel.pool_out
        - funnel.no_shape
    )
    if left != funnel.graded:
        return (
            f"漏斗不闭合：qual {funnel.qual} − no_data {funnel.no_data} − too_short "
            f"{funnel.too_short} − pool_out {funnel.pool_out} − no_shape {funnel.no_shape} "
            f"= {left} ≠ 形态池 {funnel.graded}（差 {left - funnel.graded} 只）"
        )
    if funnel.graded < 0:
        return f"形态池为负：{funnel.graded} 只"
    return None


def self_check_text(result: str | None) -> str:
    """把自检结果渲染成契约要求的 `OK` / 失败原因文本。

    功能：`self_check` 三个键取值只能是 `"OK"` 或失败原因字符串
        （`cli-contracts.md:1422`）。本函数是这层映射的唯一出口，
        避免各处各写一个 `"OK" if ... else ...`。

    参数：
        result: `check_*()` 的返回值，`None` 表示通过。

    返回：`"OK"` 或失败原因。

    异常：无。
    副作用：无。
    """
    return "OK" if result is None else result
