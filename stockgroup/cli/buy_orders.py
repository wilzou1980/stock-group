"""买入挂单生产者（`orders` 数组的买入侧，契约 `daily-write-gaps-contracts.md` §一）。

功能：
    `build_payload` 把「候选 → 能否买、买多少」收口在一个入口：逐只候选调
    `trader.buy(...)`（`traders/buy.py::plan_buy`），返回的成交计划原样放进
    order 的 `plan` 子对象（不另算 qty/费、不重算成交键；2026-12-31 裁定 #4 起
    另把候选的 `structure_cents` / `neckline_cents` 就地补进同一份 plan，供建仓
    落库两列），再补上挂单层的字段（方向、来源、执行日、价格语义）。
    `trader.buy` 返回 None 的候选不挂单。

    A/B 类的区分不是独立字段，就是 `order["price_cents"]` 空不空（`settle.py:55`
    的 `is_settleable` 唯一判据）：`right`（右交）A 类 → `price_cents=None`、
    `deferred=False`、`plan.price_cents`=参考价（次日开盘市价买）；`rightlong` /
    `leftlong` B 类 → `price_cents`=参考价（触及才成交）。

参数：无（模块级只定义常量与纯函数）。

返回：无。

异常：无（`trader.buy` 返回 None 不算错；行情缺价跳过不编价）。

W269 起本入口还担两段守卫（`rightlong-fivegates-contracts.md` §二、§三）：

    ① **禁买期**：逐候选在取到参考价之后、`trader.buy(...)` 之前调
       `trader.check_ban_period(code, as_of)`，命中即该候选不挂单，且不占同板块额度。
       `right` / `rightlong` / `leftlong` 三账户统一判；不捕获 `AttributeError`
       （`trader.conn` 未挂载时按契约抛错，不许静默放行）。
    ② **同板块 ≤2（仅 rightlong）**：占用量 = 在手持仓中同 `industry` 只数 + 本批已挂出
       买入挂单中同 `industry` 只数，达到 `config.RIGHTLONG_SECTOR_MAX_PER_INDUSTRY` 即不挂；
       按 `candidates` 给定顺序先到先得，只有真正挂出后才占额度。行业取自当日份 f10
       （`port.industry`），当日缺份 / 持仓行业不可判 → 本批全部不挂（fail-closed）。

依据：`specs/001-stockgroup-pipeline/contracts/daily-write-gaps-contracts.md` §一（1.2~1.4）、
`specs/001-stockgroup-pipeline/contracts/rightlong-fivegates-contracts.md` §二/§三（W269）。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockgroup import config
from stockgroup.account.models import SIDE_BUY, Holding

# 各账户 `source` 取值（契约 §1.2：右交「右交-A」、右长「右长-候选」、左长按是否加仓分流）
_SOURCE_RIGHT: str = "右交-A"
_SOURCE_RIGHTLONG: str = "右长-候选"
_SOURCE_LEFTLONG_FIRST: str = "左长-首仓"
_SOURCE_LEFTLONG_ADD: str = "左长-加仓"


def _source_for(trader_id: str, plan: dict[str, Any]) -> str:
    """给出买入挂单的 `source` 文案。

    功能：
        按账户标识与计划是否加仓分流：`right` → 「右交-A」；`rightlong` →
        「右长-候选」；`leftlong` → 加仓「左长-加仓」、首仓「左长-首仓」。

    参数：
        trader_id: 账户标识（`right` / `rightlong` / `leftlong`）。
        plan: `plan_buy` 返回的计划（加仓带 `is_add_position=True`）。

    返回：`source` 字符串。

    异常：无。

    副作用：无。
    """
    if trader_id == "right":
        return _SOURCE_RIGHT
    if trader_id == "rightlong":
        return _SOURCE_RIGHTLONG
    # 剩余为 leftlong：加仓有计划里的 is_add_position 标记，首仓没有
    if bool(plan.get("is_add_position")):
        return _SOURCE_LEFTLONG_ADD
    return _SOURCE_LEFTLONG_FIRST


def _attach_structure_lines(plan: dict[str, Any], candidate: Any) -> None:
    """把候选的两条结构线价透传进买入计划（2026-12-31 裁定 #4 补缺口）。

    功能：
        `plan_buy` 产出的计划不含结构线价，但建仓落库
        （`account/settle_buys.py::stop_and_neckline`）按
        `plan["structure_cents"]` 与 `plan["neckline_cents"]` 写
        `holding.stop_price_cents` / `holding.neckline_cents`。候选这两个值
        非 None 时补进同一份 plan 对象（就地补键，保持
        `order["plan"] is plan` 的对象身份）；候选该值为 None（右交的颈线）
        时不补键，计划不为空键改形。

    参数：
        plan: `trader.buy` 返回的成交计划（就地修改）。
        candidate: 候选（读 `structure_cents` / `neckline_cents`）。

    返回：无。

    异常：无。

    副作用：就地改 `plan` 字典（补两个可选键）。
    """
    structure_cents = getattr(candidate, "structure_cents", None)
    neckline_cents = getattr(candidate, "neckline_cents", None)
    if structure_cents is not None:
        plan.setdefault("structure_cents", int(structure_cents))
    if neckline_cents is not None:
        plan.setdefault("neckline_cents", int(neckline_cents))


def build_buy_orders(
    trader: Any,
    candidates: list[Any],
    *,
    as_of: date,
    as_of_text: str,
    cash_cents: int,
    total_asset_cents: int,
    holdings: list[Holding],
    port: Any,
    next_date_text: str,
    conn: Any,
) -> list[dict[str, Any]]:
    """把候选列表装成买入挂单数组（每张挂单 12 键，含原样 `plan`）。

    功能：
        逐只候选：
        ① 参考价 = `trader_run.last_close_cents(port, code, as_of_text)`；
           取不到收盘价 → 该候选跳过（缺价不得编价）。
        ② `trader.buy(candidate, as_of, 参考价, cash_cents, total_asset_cents,
           held_codes, holding=..., bars=..., valuation=..., indicators=...)`
           ——返回 None → 该候选不挂单（不是错误）。
        ③ 挂单字典：`price_cents` 在 `right` 账户为 None（A 类开盘市价），
           其余账户为参考价（B 类触及成交）；`exec_date = next_date_text`
           （次日未入库时为 `""`，不编日期）；`qty = plan["qty"]`；
           `plan` 原样放入（不重算成交键），候选的 `structure_cents` /
           `neckline_cents` 非 None 时就地补进该 plan（`_attach_structure_lines`）。
        ④ 禁买期命中 → 不挂单（W269 §三，三账户统一）。
        ⑤ `rightlong` 同板块占用量已达 2 → 不挂单（W269 §二，先到先得；
           持仓行业不可判则本批直接返回空列表）。
        现金/总资产在每张挂单之间**不递减**（挂单是计划，成交由 `settle-orders`
        判定）。

    参数：
        trader: 策略实例（`TraderBase` 子类），提供 `.buy(...)` 与 `.trader_id`。
        candidates: `scan_candidates` 的返回（已按策略排序）。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        cash_cents: 当日可用现金（分）。
        total_asset_cents: 当日总资产（分）。
        holdings: 在手持仓（`load_holdings` 的返回）。
        port: 只读行情端口（取收盘价、日 K、估值、指标）。
        next_date_text: 次一交易日 `'YYYY-MM-DD'`；无次日行情时传 `""`。
        conn: 只读连接（加仓路径判条件用）。

    返回：
        挂单字典列表；无可买候选或全部被 `trader.buy` 拒绝时返回空列表 `[]`。

    异常：无（`trader.buy` 的失败路径均转成 None 返回）。

    副作用：只读数据库与行情端口（`plan_buy` 加仓路径的 SELECT、`port.industry`
        读当日份 f10 CSV）。
    """
    from stockgroup.cli.trader_run import last_close_cents

    held_codes = [holding.code for holding in holdings]
    # 已持仓按代码建索引：加仓路径要拿同名持仓行
    holding_by_code: dict[str, Holding] = {
        holding.code: holding for holding in holdings
    }
    trader_id = str(trader.trader_id)
    # 同板块占用量：只对右长生效（W269 契约 §2.1 范围），初值取在手持仓的行业分布
    sector_counts: dict[str, int] = {}
    if trader_id == "rightlong":
        for holding in holdings:
            holding_industry = port.industry(holding.code, as_of_text)
            # 任一持仓行业不可判：无法判断已占用板块，按 fail-closed 本批全部不挂
            if holding_industry is None:
                return []
            sector_counts[holding_industry] = sector_counts.get(holding_industry, 0) + 1
    orders: list[dict[str, Any]] = []
    for candidate in candidates:
        price_cents = last_close_cents(port, candidate.code, as_of_text)
        if price_cents is None:
            continue
        # 禁买期：止损后 5 个交易日内不买（三账户统一；命中不占同板块额度）
        if trader.check_ban_period(candidate.code, as_of):
            continue
        candidate_industry: str | None = None
        if trader_id == "rightlong":
            candidate_industry = port.industry(candidate.code, as_of_text)
            # 候选自身行业不可判：只剔该只（不用旧日期份顶当日）
            if candidate_industry is None:
                continue
            if sector_counts.get(candidate_industry, 0) >= (
                config.RIGHTLONG_SECTOR_MAX_PER_INDUSTRY
            ):
                continue
        plan = trader.buy(
            candidate,
            as_of,
            price_cents,
            cash_cents,
            total_asset_cents,
            held_codes,
            holding=holding_by_code.get(candidate.code),
            bars=port.bars(candidate.code, as_of_text, config.LEFTLONG_MIN_BARS),
            valuation=port.valuation(candidate.code, as_of_text),
            indicators=port.indicators(candidate.code, as_of_text),
        )
        if plan is None:
            continue
        # 结构线价透传（2026-12-31 裁定 #4）：候选 → plan，供建仓落库两列
        _attach_structure_lines(plan, candidate)
        # 先到先得：只有真正挂出之后才占用本板块额度（trader.buy 返回 None 的不占）
        if candidate_industry is not None:
            sector_counts[candidate_industry] = (
                sector_counts.get(candidate_industry, 0) + 1
            )
        # A 类（right）挂单价留空走次日开盘价；B 类挂单价 = 当日参考价
        order_price: int | None = None if trader_id == "right" else price_cents
        orders.append(
            {
                "code": candidate.code,
                "name": candidate.name,
                "side": SIDE_BUY,
                "source": _source_for(trader_id, plan),
                "op_type": SIDE_BUY,
                "price_cents": order_price,
                "exec_date": next_date_text,
                "deferred": False,
                "reason": str(candidate.reason),
                "close_reason": "",
                "qty": int(plan["qty"]),
                "plan": plan,
            }
        )
    return orders
