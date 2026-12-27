"""左长「计划内分批」加仓判定（契约 §2.7② 五条件 + §2.7③ 成本重算）。

功能：
    把「已持仓还能不能再买一批」这一件事从 `base.py` 里独立出来。放独立模块而不是
    塞进基类，是为了守住单文件 600 行上限（Q-23，开发经理 2026-12-05 定）——
    `traders/base.py` 已有 580 行，再写 150 行加仓判定必然超限。

    适用范围**只有左长**（`leftlong`）。右长（`rightlong`）与右交（`right`）按
    契约 §2.7① 维持硬禁止，本模块对这两个账户一律返回不允许，不给任何开口子路径。

    五条件（契约 §2.7② 原文定义，一个不加、一个不减）：

    1. **4/4 门槛**：当日重新通过 L_S 五门且四道基本面门槛全过；
    2. **预算内**：本轮累计投入（含费）+ 本批金额 <= 单只预算（建仓当时总资产 1/3）；
    3. **批间距**：距上一批成交日 >= 5 个交易日（上一批日计第 1 日，第 6 日才可加）；
    4. **每批上限**：本批金额 <= 该标的预算 × 1/3；
    5. **合计上限**：该标的累计投入 <= 总资产 1/3（金额上限，不是现金门槛）。

    另有两条禁止项：距 MA60 正乖离 > 30% 不得加仓；同一标的同日既买又卖不得发生。
    「已入 8.2 降档区间」这一条**无可判定定义**（左长手册全文只在第 12.2 条提到该词，
    没有 8.2 的编号章节与判据），本模块不实现、不猜，缺口登记在 W40 回执。

参数：无。
返回：无。
异常：`check_add_position` 不抛业务异常，一律以「不允许 + 理由」返回。
副作用：只读数据库（三条 SELECT），不写任何表。

依据：`docs/决策/拍板记录_20261207_Q27_Q33.md` §三、
     `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.7②③。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.fees import compute_fees
from stockgroup.account.models import SIDE_BUY, SIDE_SELL, Holding
from stockgroup.account.position import affordable_qty, position_limit
from stockgroup.traders.leftlong import recheck_five_gates
from stockgroup.traders.types import LOT_SIZE

# 成本价保留 4 位小数（契约 §2.7③ 的 `quantize(Decimal('0.0001'))`）
_RATIO_STEP: Decimal = Decimal("0.0001")

# 分与元的换算：库内金额一律整数分，价格展示才换成元
_CENTS_PER_YUAN: int = 100

# 唯一开放分批的账户标识（契约 §2.7② 与拍板记录 §3.2）
ADD_POSITION_ACCOUNT: str = "leftlong"


@dataclass(slots=True)
class AddPositionDecision:
    """一次「能否加仓」的判定结果。

    功能：
        把「允许不允许、卡在哪一条、允许时这一批买多少、合并后成本多少」四件事
        一起返回，避免调用方二次推断。不允许时所有数量字段保持 0。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # 是否允许本批加仓
    allowed: bool
    # 不允许的原因；允许时为空串
    reason: str
    # 本批股数（股，已取整到整手）；不允许时为 0
    qty: int = 0
    # 本批成交价（分/股）
    price_cents: int = 0
    # 本批手续费（分）；买入无印花税
    fee_cents: int = 0
    # 本批成交额（分）= 价格 × 股数，不含费
    amount_cents: int = 0
    # 本批含费总成本（分）= 成交额 + 手续费
    cost_total_cents: int = 0
    # 合并后持仓股数（股）
    qty_new: int = 0
    # 合并后含费总成本（分）
    cost_total_new_cents: int = 0
    # 合并后含费成本价（分/股，整数），落 `holding.cost_px_cents`
    cost_px_new_cents: int = 0
    # 合并后含费成本价（元，4 位小数），对应契约 §2.7⑤ 的 `cost_px_new`
    cost_px_new_yuan: Decimal = Decimal("0.0000")


def merge_cost(
    qty_old: int,
    cost_total_old_cents: int,
    batch_cost_total_cents: int,
    batch_qty: int,
) -> tuple[int, int, int, Decimal]:
    """按契约 §2.7③ 的唯一口径合并成本。

    功能：
        `qty_new = qty_old + 本批股数`；`cost_total_new = 旧含费总成本 + 本批含费总成本`
        （买入无印花税，本批含费总成本 = 成交额 + 佣金）；
        **`cost_px_new` 必须由 `cost_total_new / qty_new` 反算**，绝不用两批单价
        加权平均另算一遍——两条路会因四舍五入差一分，契约点了名禁止。

    参数：
        qty_old: 原持股数（股）。
        cost_total_old_cents: 原含费总成本（分）。
        batch_cost_total_cents: 本批含费总成本（分）。
        batch_qty: 本批股数（股）。

    返回：
        (合并后股数, 合并后含费总成本分, 合并后含费成本价分/股整数, 含费成本价元 4 位)。

    异常：
        ValueError: 原股数或本批股数非正，或合并后股数为 0 时抛出。

    副作用：无（纯计算）。
    """
    if qty_old <= 0 or batch_qty <= 0:
        raise ValueError(
            f"合并成本要求股数为正，实得旧 {qty_old} 股、本批 {batch_qty} 股"
        )
    qty_new = qty_old + batch_qty
    cost_total_new_cents = cost_total_old_cents + batch_cost_total_cents
    # 成本价一律由总成本 ÷ 股数反算：分/股取整到分，元价再按 4 位小数呈现
    cost_px_new_cents = int(
        (Decimal(cost_total_new_cents) / Decimal(qty_new)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )
    cost_px_new_yuan = (
        Decimal(cost_total_new_cents) / Decimal(qty_new) / Decimal(_CENTS_PER_YUAN)
    ).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
    return qty_new, cost_total_new_cents, cost_px_new_cents, cost_px_new_yuan


def _fundamental_gates(indicators: dict[str, Any] | None) -> tuple[bool, str]:
    """判定四道基本面门槛（需求文档 F1~F4，契约 §2.7② 条件 1 的后半句）。

    功能：
        F1 `np_kcf_ytd > 0`；F2 `deduct_q > 0 且 deduct_qoq > 0`；
        F3 `roe_w >= 8`；F4 `cf_to_np_status == '正常' 且 cf_to_np >= 0.5`。
        **任一缺失或不过即整条不过**——数据缺失不当作通过（`csv-contracts.md`
        明令禁止把缺数据 fillna 成 0 蒙过判据）。

        注意 F2 需要 `deduct_q` / `deduct_qoq` 两列，而 `DataPort.indicators()`
        契约只声明 `pe_ttm / roe_w / np_yoy 等`、`stockgroup/data/contracts.py` 的
        `INDICATORS_COLUMNS` 33 列里也没有这两列（它们在 data_hub 的 `财务/derived`
        数据集里）。所以实跑时 F2 通常判不过、加仓被拒——这是**如实 fail-closed**，
        不是实现偷懒，缺口已在 W40 回执列明。

    参数：
        indicators: 财务指标字典；None 表示取不到。

    返回：
        (是否全过, 说明)。不过时说明点明卡在 F 几。

    异常：无（无法解析的项按不过处理）。

    副作用：无。
    """
    if not indicators:
        return False, "基本面门槛：财务指标取不到"
    # F1 扣非归母净利为正
    np_kcf_ytd = _as_decimal(indicators.get("np_kcf_ytd"))
    if np_kcf_ytd is None or np_kcf_ytd <= 0:
        return (
            False,
            f"F1 扣非归母净利不为正（np_kcf_ytd={indicators.get('np_kcf_ytd')!r}）",
        )
    # F2 单季扣非为正且环比为正
    deduct_q = _as_decimal(indicators.get("deduct_q"))
    deduct_qoq = _as_decimal(indicators.get("deduct_qoq"))
    if deduct_q is None or deduct_qoq is None:
        return False, "F2 缺 deduct_q / deduct_qoq（DataPort.indicators 未提供这两列）"
    if deduct_q <= 0 or deduct_qoq <= 0:
        return False, f"F2 单季扣非 {deduct_q} 或环比 {deduct_qoq} 不为正"
    # F3 加权 ROE 不低于 8%
    roe_w = _as_decimal(indicators.get("roe_w"))
    if roe_w is None or roe_w < config.FUNDAMENTAL_ROE_MIN:
        return (
            False,
            f"F3 加权 ROE {indicators.get('roe_w')!r} 低于 {config.FUNDAMENTAL_ROE_MIN}%",
        )
    # F4 现金流状态正常且现金/净利不低于 0.5
    cf_status = str(indicators.get("cf_to_np_status") or "").strip()
    cf_to_np = _as_decimal(indicators.get("cf_to_np"))
    if cf_status != "正常":
        return False, f"F4 现金流状态 {cf_status!r} 不是「正常」"
    if cf_to_np is None or cf_to_np < config.FUNDAMENTAL_CF_TO_NP_MIN:
        return (
            False,
            f"F4 现金/净利 {indicators.get('cf_to_np')!r} 低于 {config.FUNDAMENTAL_CF_TO_NP_MIN}",
        )
    return True, ""


def _as_decimal(value: Any) -> Decimal | None:
    """把字段原值转成 Decimal，转不了返回 None。

    功能：
        判据比较一律走 Decimal，禁用 float；空值、空串、非法文本统一返回 None，
        由调用方按「缺失即不过」处理，不做静默补 0。

    参数：
        value: 字段原值，可能是 str / int / Decimal / None。

    返回：Decimal 或 None。

    异常：无（解析失败返回 None）。

    副作用：无。
    """
    if value is None or value == "":
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (ArithmeticError, ValueError):
        return None
    if not parsed.is_finite():
        return None
    return parsed


def _last_buy_date(
    conn: Any, account_id: str, code: str, as_of_text: str
) -> str | None:
    """取该标的最近一笔买入的成交日（契约 §2.7② 条件 3 的数据来源）。

    功能：
        必须带 `trade_date <= as_of`，否则会读到未来；只认 `side='买入'`。

    参数：
        conn: 只读连接（由调用方注入，本模块不 import sqlite3）。
        account_id: 账户标识。
        code: 6 位股票代码。
        as_of_text: 判定日 `'YYYY-MM-DD'`。

    返回：最近买入日；从未买入过返回 None。

    异常：
        AttributeError: conn 为 None 时抛出（不许静默当作「没有上一批」）。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT max(trade_date) FROM trade"
        " WHERE account_id = ? AND code = ? AND side = ? AND trade_date <= ?",
        (account_id, code, SIDE_BUY, as_of_text),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] is not None else None


def _last_buy_cost_total(
    conn: Any, account_id: str, code: str, as_of_text: str
) -> int | None:
    """取该标的最近一笔买入的含费成交金额（契约 §2.7② 条件 4 的数据来源）。

    功能：
        条件④ 的递减基数是「上一批**实际成交金额**」，不是累计成本。累计成本
        ×0.8 会越算越松（累计越大、上限越大），方向正好相反；W54 曾在调用处
        误传 `holding.cost_total_cents`，W59 按契约订正为本函数。

        取数口径与 `_last_buy_date` 一致：必须带 `trade_date <= as_of`（否则读到
        未来）、只认 `side='买入'`。区别在于要取「最近一笔」的金额，而
        `max(trade_date)` 可能命中同日多笔，故按主键 `id DESC` 取那一笔，
        **不做 SUM**——SUM 会把同标的全部历史买入加起来，等于又回到累计口径。

    参数：
        conn: 只读连接（由调用方注入，本模块不 import sqlite3）。
        account_id: 账户标识。
        code: 6 位股票代码。
        as_of_text: 判定日 `'YYYY-MM-DD'`。

    返回：
        最近一笔买入的 `cost_total_cents`（分）；
        从未买入过、该笔为 NULL、或 ≤0 时返回 None，由调用方 fail-closed。

    异常：
        AttributeError: conn 为 None 时抛出（不许静默当作「拿不到就放过」）。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT cost_total_cents FROM trade"
        " WHERE account_id = ? AND code = ? AND side = ? AND trade_date <= ?"
        " ORDER BY id DESC LIMIT 1",
        (account_id, code, SIDE_BUY, as_of_text),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    cost_total_cents = int(row[0])
    return cost_total_cents if cost_total_cents > 0 else None


def _trading_days_between(conn: Any, start: str, end: str) -> int:
    """数区间 [start, end] 内已灌的交易日个数。

    功能：
        交易日历取 `bar` 表 `kind='daily'` 的 `DISTINCT trade_date`，**不按 code
        过滤**（与 `check_ban_period` 同源）——按 code 过滤时，标的自己停牌会把
        天数算少、把批间距放短。

        契约口径是「上一批日计第 1 日，第 6 个交易日才可加」，所以本函数返回 6
        才表示可加。

    参数：
        conn: 只读连接。
        start: 起始日 `'YYYY-MM-DD'`（含）。
        end: 结束日 `'YYYY-MM-DD'`（含）。

    返回：交易日个数（>= 2 表示含首尾两天）。

    异常：
        AttributeError: conn 为 None 时抛出。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT count(DISTINCT trade_date) FROM bar"
        " WHERE kind = 'daily' AND trade_date BETWEEN ? AND ?",
        (start, end),
    ).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _traded_today(conn: Any, account_id: str, code: str, as_of_text: str) -> bool:
    """判断该账户该标的是否已有一笔卖出落在当日。

    功能：
        禁止项「同一标的同日既买又卖不得发生」（左脚手册第 12.2 条）。
        只要当日已有卖出记录，本批买入即被拒。

    参数：
        conn: 只读连接。
        account_id: 账户标识。
        code: 6 位股票代码。
        as_of_text: 判定日 `'YYYY-MM-DD'`。

    返回：True 表示当日已卖过、不得再买。

    异常：
        AttributeError: conn 为 None 时抛出。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT count(*) FROM trade"
        " WHERE account_id = ? AND code = ? AND side = ? AND trade_date = ?",
        (account_id, code, SIDE_SELL, as_of_text),
    ).fetchone()
    return bool(row is not None and int(row[0]) > 0)


def _ma60_deviation(bars: list[dict[str, Any]]) -> Decimal | None:
    """算当日收盘相对 MA60 的正乖离率。

    功能：
        禁止项「距 MA60 正乖离 >30% 不得加仓」。MA60 取最近 `config.MA_LONG_WINDOW`
        根收盘的算术平均（与 `right.py` 里 MA60 的算法同口径）；根数不足返回 None。

    参数：
        bars: 截至当日的日 K 升序列表。

    返回：乖离率（Decimal，正数表示高于 MA60）；样本不足或均线非正返回 None。

    异常：无。

    副作用：无。
    """
    window = config.MA_LONG_WINDOW
    if len(bars) < window:
        return None
    closes = [Decimal(int(bar["close_cents"])) for bar in bars[-window:]]
    ma = sum(closes) / Decimal(window)
    if ma <= 0:
        return None
    return (closes[-1] / ma - 1).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)


def check_add_position(
    trader_id: str,
    holding: Holding,
    as_of: date,
    price_cents: int,
    cash_cents: int,
    total_asset_cents: int,
    bars: list[dict[str, Any]],
    valuation: dict[str, Any] | None,
    indicators: dict[str, Any] | None,
    conn: Any,
    budget_cents: int | None = None,
) -> AddPositionDecision:
    """判定能否对该持仓再加一批（契约 §2.7② 五条件 + 两条禁止项）。

    功能：
        只算不下单：返回「允许 / 不允许 + 卡在哪一条」以及允许时的本批数量与
        合并后成本。落库仍由调用方负责（与 `buy`/`sell` 同一分工）。

        **账户类型先分流**：非 `leftlong` 一律直接不允许，右长与右交的硬禁止
        在这里收口，不进入五条件判定。

        条件顺序按契约表走，先判不需要数据库的条件，减少 SELECT 次数。

    参数：
        trader_id: 账户标识，取自 `TraderBase.trader_id`。
        holding: 已持仓（提供股数、含费总成本、止损价、买入日）。
        as_of: 判定日。
        price_cents: 本批计划成交价（分/股）。
        cash_cents: 可用现金（分）。
        total_asset_cents: 当前总资产（分）。
        bars: 截至当日的日 K 升序列表（条件 1 与禁止项用）。
        valuation: 估值分位字典（条件 1 用）。
        indicators: 财务指标字典（条件 1 的四道基本面门槛用）。
        conn: 只读连接（条件 3 与禁止项用）；None 时直接不允许。
        budget_cents: 单只预算（分）。契约定义是**建仓当时总资产的 1/3**，
            但历史总资产没有落库字段，调用方若不传则按当前总资产 1/3 计，
            这一处差异已在 W40 回执列明。

    返回：
        `AddPositionDecision`；不允许时 `allowed=False` 且 `reason` 说明卡点。

    异常：无（所有失败路径都转成「不允许 + 理由」）。

    副作用：
        只读数据库（最多三次 SELECT），不写任何表。
    """
    # 分流：只有左长开放分批（契约 §2.7① 右长/右交硬禁止）
    if trader_id != ADD_POSITION_ACCOUNT:
        return AddPositionDecision(
            allowed=False,
            reason=f"账户 {trader_id} 不支持加仓（契约 §2.7①：只有 {ADD_POSITION_ACCOUNT} 开放计划内分批）",
        )
    if conn is None:
        return AddPositionDecision(allowed=False, reason="连接未注入，无法判定批间距")
    if price_cents <= 0 or cash_cents <= 0:
        return AddPositionDecision(allowed=False, reason="计划成交价或可用现金非正")
    if total_asset_cents <= 0:
        return AddPositionDecision(allowed=False, reason="总资产非正，仓位上限无意义")
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)

    # 条件 1：当日重新通过 L_S 五门 + 四道基本面门槛
    gates_ok, gates_reason = recheck_five_gates(valuation, bars)
    if not gates_ok:
        return AddPositionDecision(
            allowed=False, reason=f"条件①4/4 门槛不过：{gates_reason}"
        )
    fundamentals_ok, fundamentals_reason = _fundamental_gates(indicators)
    if not fundamentals_ok:
        return AddPositionDecision(
            allowed=False, reason=f"条件①4/4 门槛不过：{fundamentals_reason}"
        )

    # 禁止项：同一标的同日既买又卖
    if _traded_today(conn, trader_id, holding.code, as_of_text):
        return AddPositionDecision(
            allowed=False, reason="禁止项：同一标的当日已有卖出，不得再买"
        )

    # 禁止项：距 MA60 正乖离 > 30% 属高位追涨
    deviation = _ma60_deviation(bars)
    if deviation is not None and deviation > config.ADD_POSITION_MAX_MA60_DEVIATION:
        return AddPositionDecision(
            allowed=False,
            reason=f"禁止项：距 MA60 正乖离 {deviation * Decimal(100)}% 超过 "
            f"{config.ADD_POSITION_MAX_MA60_DEVIATION * Decimal(100)}%",
        )
    # 说明：禁止项里的「或已入 8.2 降档区间」无判据定义，不实现，缺口见 W40 回执。

    # 条件 3：批间距 —— 上一批日计第 1 日，第 6 个交易日才可加
    last_buy = _last_buy_date(conn, trader_id, holding.code, as_of_text)
    if last_buy is None:
        return AddPositionDecision(
            allowed=False, reason="条件③批间距：查不到任何买入成交，无法定上一批"
        )
    span_days = _trading_days_between(conn, last_buy, as_of_text)
    if span_days <= config.ADD_POSITION_MIN_TRADING_DAYS:
        return AddPositionDecision(
            allowed=False,
            reason=f"条件③批间距：距上一批 {last_buy} 仅 {span_days} 个交易日，"
            f"需超过 {config.ADD_POSITION_MIN_TRADING_DAYS} 个（第 6 个交易日才可加）",
        )

    # 条件 2 与 5 的两条金额上限：预算（建仓时口径）与当前总资产 1/3
    budget = (
        budget_cents if budget_cents is not None else _budget_cents(total_asset_cents)
    )
    total_cap_cents = _budget_cents(total_asset_cents)
    # 条件 4：每批上限 = min(上一批实际成交金额 × 80%, 预算 ÷ 3)（Q-35 拍板）
    # 基数必须是「上一批实际成交金额」——取 trade 表最近一笔 side='买入' 的
    # cost_total_cents，**不是** holding.cost_total_cents（那是累计成本，
    # 乘 0.8 会越算越松）。W59 按契约 §2.7② 条件 4 订正。
    last_batch_cost_total = _last_buy_cost_total(
        conn, trader_id, holding.code, as_of_text
    )
    if last_batch_cost_total is None:
        # fail-closed：拿不到上一批金额就拒绝加仓，不许退化成累计成本
        return AddPositionDecision(
            allowed=False,
            reason="条件④每批上限：查不到上一批买入的成交金额（trade.cost_total_cents 缺失或非正），"
            "无法按「前一批 × 80%」递减，拒绝加仓",
        )
    per_batch_cap = per_batch_cap_cents(budget, last_batch_cost_total)
    # 条件 2：预算内（累计含费 + 本批金额 <= 预算）
    remaining_budget = budget - holding.cost_total_cents
    # 条件 5：合计上限（累计含费 <= 总资产 1/3）
    remaining_total = total_cap_cents - holding.cost_total_cents
    if remaining_budget <= 0:
        return AddPositionDecision(
            allowed=False,
            reason=f"条件②预算内：累计投入 {holding.cost_total_cents} 分已用满预算 {budget} 分",
        )
    if remaining_total <= 0:
        return AddPositionDecision(
            allowed=False,
            reason=f"条件⑤合计上限：累计投入 {holding.cost_total_cents} 分已达总资产 1/3 上限 {total_cap_cents} 分",
        )

    # 条件 4：每批上限（本批金额 <= 预算 × 1/3）。四项上限取最紧的一个再算股数
    cap_cents = min(per_batch_cap, remaining_budget, remaining_total, cash_cents)
    qty = affordable_qty(price_cents, cap_cents, LOT_SIZE)
    if qty <= 0:
        return AddPositionDecision(
            allowed=False,
            reason=f"条件④每批上限：可用额度 {cap_cents} 分不足一手（{price_cents} 分/股 × {LOT_SIZE} 股）",
        )
    amount_cents = price_cents * qty
    fee_yuan, _tax_yuan = compute_fees(
        SIDE_BUY, Decimal(amount_cents) / Decimal(_CENTS_PER_YUAN)
    )
    fee_cents = int(
        (fee_yuan * Decimal(_CENTS_PER_YUAN)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )
    cost_total_cents = amount_cents + fee_cents
    # 含费后若超出最紧上限，退一手再算（佣金会让「成交额刚好卡线」超出去几分）
    while cost_total_cents > cap_cents and qty > LOT_SIZE:
        qty -= LOT_SIZE
        amount_cents = price_cents * qty
        fee_yuan, _tax_yuan = compute_fees(
            SIDE_BUY, Decimal(amount_cents) / Decimal(_CENTS_PER_YUAN)
        )
        fee_cents = int(
            (fee_yuan * Decimal(_CENTS_PER_YUAN)).quantize(
                Decimal(1), rounding=ROUND_HALF_UP
            )
        )
        cost_total_cents = amount_cents + fee_cents
    if cost_total_cents > cap_cents:
        return AddPositionDecision(
            allowed=False,
            reason=f"条件④每批上限：含费成本 {cost_total_cents} 分超出可用额度 {cap_cents} 分",
        )

    qty_new, cost_total_new, cost_px_new_cents, cost_px_new_yuan = merge_cost(
        holding.qty, holding.cost_total_cents, cost_total_cents, qty
    )
    return AddPositionDecision(
        allowed=True,
        reason="",
        qty=qty,
        price_cents=price_cents,
        fee_cents=fee_cents,
        amount_cents=amount_cents,
        cost_total_cents=cost_total_cents,
        qty_new=qty_new,
        cost_total_new_cents=cost_total_new,
        cost_px_new_cents=cost_px_new_cents,
        cost_px_new_yuan=cost_px_new_yuan,
    )


def _budget_cents(total_asset_cents: int) -> int:
    """按总资产算单只预算（分）。

    功能：
        单只预算 = 总资产 ÷ 3（`config.POSITION_SIZE_DIVISOR`），走 `position_limit`
        这一处唯一实现，不在本模块重写除法。

    参数：
        total_asset_cents: 总资产（分）。

    返回：单只预算（分）。

    异常：
        ValueError: 总资产非正时由 `position_limit` 抛出。

    副作用：无（纯计算）。
    """
    limit_yuan = position_limit(Decimal(total_asset_cents) / Decimal(_CENTS_PER_YUAN))
    return int(
        (limit_yuan * Decimal(_CENTS_PER_YUAN)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def first_batch_budget_cents(budget_cents: int) -> int:
    """算首批建仓金额上限（分）。

    功能：
        首批 = 该标的预算 × 40%（`config.ADD_POSITION_FIRST_RATIO`），依据 Q-35
        拍板（`docs/决策/拍板记录_20261207_Q35.md` §一、§四）。**首批不受条件④
        「每批 ≤ 预算 1/3」约束**——那条只在加仓判定语境里，首批走建仓路径，
        40% > 33.33% 是决策文件 §三 已登记并处理过的冲突。

        本函数只做乘法与取整，不含「是否左长」的判断：账户类型的分流在调用方
        （`buy.plan_buy`），因为右长/右交根本不走分批。

    参数：
        budget_cents: 该标的预算（分），即总资产 ÷ 3。

    返回：首批金额上限（分），四舍五入到整分。

    异常：
        ValueError: 预算非正时抛出（负预算的 40% 无意义）。

    副作用：无（纯计算）。
    """
    if budget_cents <= 0:
        raise ValueError(f"首批预算必须为正，实得 {budget_cents} 分")
    return int(
        (Decimal(budget_cents) * config.ADD_POSITION_FIRST_RATIO).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def per_batch_cap_cents(budget_cents: int, last_batch_cost_total_cents: int) -> int:
    """算第 2 批及以后每一批的金额上限（分）。

    功能：
        上限 = **min(上一批实际成交金额 × 80%, 预算 ÷ 3)**（Q-35 拍板）。

        - 左边是手册 `左侧交易原则与纪律（重建）.md:89` 的「其后每批金额 ≤ 前一批
          的 80%」，比例取 `config.ADD_POSITION_DECAY_RATIO`；
        - 右边是契约 §2.7② 条件④ 的「每批 ≤ 预算 1/3」，即
          `config.ADD_POSITION_BATCH_DIVISOR`。决策文件 §3.2 已论证：首批 40% 之后
          每一批的 80% 递减值恒小于 33.33%（第 2 批 32.00%、第 3 批 25.60%…），
          所以右边**恒不生效，保留它只是保险**，不许删。

        「上一批实际成交金额」取 `trade` 表最近一笔 `side='买入'` 的
        `cost_total_cents`（由调用方用 `_last_buy_cost_total` 取出后传入），
        **不是** `holding.cost_total_cents`。后者是累计含费成本，乘 0.8 会
        随批数增加越来越大，等于逐批放宽而不是递减——方向正好相反。
        W59 按契约 §2.7② 条件 4 订正（W54 原写法传的是累计成本）。

    参数：
        budget_cents: 该标的预算（分），即总资产 ÷ 3。
        last_batch_cost_total_cents: 上一批实际含费成交金额（分），
            调用方传 `_last_buy_cost_total(...)` 的返回值。

    返回：本批金额上限（分），取两者较小值。

    异常：
        ValueError: 预算非正，或上一批金额非正时抛出（无法做递减）。

    副作用：无（纯计算）。
    """
    if budget_cents <= 0:
        raise ValueError(f"每批上限的预算必须为正，实得 {budget_cents} 分")
    if last_batch_cost_total_cents <= 0:
        raise ValueError(
            f"上一批实际成交金额必须为正，实得 {last_batch_cost_total_cents} 分"
        )
    decay_cap = int(
        (
            Decimal(last_batch_cost_total_cents) * config.ADD_POSITION_DECAY_RATIO
        ).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    divisor_cap = int(
        (Decimal(budget_cents) / config.ADD_POSITION_BATCH_DIVISOR).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )
    return min(decay_cap, divisor_cap)


__all__ = [
    "ADD_POSITION_ACCOUNT",
    "AddPositionDecision",
    "check_add_position",
    "first_batch_budget_cents",
    "merge_cost",
    "per_batch_cap_cents",
]
