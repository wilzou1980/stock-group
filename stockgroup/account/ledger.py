"""账户资金流水与四等式校验。

功能：
    把「钱怎么流」这一件事集中在一处：
    ㈠ 买入支出 = 成交额 + 手续费（买入税为 0）；
    ㈡ 卖出收入 = 成交额 − 手续费 − 印花税；
    ㈢ 现金 = 本金 − Σ买入支出 + Σ卖出净得（式④）；
    ㈣ 四等式任一不平即抛 `GateFailure`，绝不允许带着不平的账出报告。

参数：无。
返回：无。
异常：`check_equations` 在等式不平时抛 `GateFailure`。
副作用：无（本模块纯计算，不读写数据库；落库由 `data/store.py` 负责）。

依据：`trader-contracts.md` §2.6、`spec.md` FR-066/FR-142/FR-144/FR-158。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup import config
from stockgroup.account.fees import buy_cost_total, sell_net_proceeds
from stockgroup.errors import GateFailure

# 比率保留四位小数的刻度：与 golden_20261204.json 的收益率口径一致
_RATIO_STEP: Decimal = Decimal("0.0001")

# 成本取整刻度：整数分（1 分），与 `settle._CENT_STEP = Decimal(1)` 同刻度
_CENT_STEP: Decimal = Decimal(1)

# 分到元的换算刻度：整数分 ÷ 100 得到元
_CENTS_PER_YUAN: int = 100


def require_ledger_writable() -> None:
    """检查账本落库开关是否允许写入。

    功能：
        G-03 `ledger` 键的唯一裁决点：读 `config.source_of("ledger")`，
        取值不是 `program`（即 `legacy` 或缺失回落）时拒绝程序落库。
        只拦 `--commit` 的写链路，预览不调用本函数。

    参数：无。

    返回：无（允许写入时静默返回）。

    异常：
        `GateFailure`: 开关不是 `program` 时抛出，消息含 `ledger=legacy`，
            由 `cli.main()` 翻成退出码 2，此时四表与现金零变化。

    副作用：只读 `switches.json`，不写任何文件。
    """
    source = config.source_of("ledger")
    if source != "program":
        raise GateFailure(
            f"ledger=legacy：程序账本落库已停用（switches.json 的 ledger 为 {source}），"
            "拒绝 --commit 写入；四表与 account.cash_cents 零写入"
        )


def cents_to_yuan(cents: int) -> Decimal:
    """把整数分换算成元（两位小数）。

    功能：报告与日志一律以元呈现，但内部一律以分计算，换算只在本函数发生。

    参数：
        cents: 金额（分）。

    返回：金额（元，两位小数）。

    异常：
        TypeError: 入参不是 int 时抛出（字符串与浮点会静默丢精度）。

    副作用：无（纯计算）。
    """
    if not isinstance(cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(cents).__name__}")
    return (Decimal(cents) / Decimal(_CENTS_PER_YUAN)).quantize(Decimal("0.01"))


def cash_after_trades(
    principal_cents: int,
    buy_cost_cents: list[int],
    sell_proceeds_cents: list[int],
) -> int:
    """按式④算期末现金。

    功能：
        现金 = 本金 − Σ买入支出 + Σ卖出净得。买入支出含手续费（税为 0），
        卖出净得已扣手续费与印花税。三项都是整数分，直接整数加减，不经过 float。

    参数：
        principal_cents: 本金（分）。
        buy_cost_cents: 各笔买入的含费支出（分）。
        sell_proceeds_cents: 各笔卖出的净得（分）。

    返回：期末现金（分）。

    异常：
        ValueError: 任一金额为负时抛出（负的买入支出说明调用方传错方向）。

    副作用：无（纯计算）。
    """
    if principal_cents < 0:
        raise ValueError(f"本金不能为负，收到 {principal_cents} 分")
    for item in buy_cost_cents:
        if item < 0:
            raise ValueError(f"买入支出必须为正，收到 {item} 分")
    cash = principal_cents - sum(buy_cost_cents) + sum(sell_proceeds_cents)
    return int(cash)


def cumulative_return_pct(total_asset_cents: int) -> Decimal:
    """按式③算累计收益率（百分点）。

    功能：
        分母**恒为本金 200,000 元**，不随总资产漂移；当日盈亏率的分母是前一日总资产，
        两者故意不同，不要合并成一个函数（`test_ledger_equations.py` 专门区分这两条）。

    参数：
        total_asset_cents: 总资产（分）。

    返回：累计收益率，单位「百分点」，保留 4 位小数。

    异常：
        ValueError: 本金常量为非正时抛出（配置被改坏）。

    副作用：无（纯计算）。
    """
    if config.PRINCIPAL_CENTS <= 0:
        raise ValueError(f"本金常量必须为正，实得 {config.PRINCIPAL_CENTS} 分")
    ratio = (Decimal(total_asset_cents) / Decimal(config.PRINCIPAL_CENTS) - 1) * 100
    return ratio.quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)


def daily_return_pct(profit_day_cents: int, prev_total_asset_cents: int) -> Decimal:
    """按口径算当日盈亏率（百分点）。

    功能：
        分母是**前一交易日总资产**（每位交易员各自不同），不是本金、也不是当日总资产；
        前一日总资产非正时无法算率，按 0 处理并让调用方在报告里注明「首日无率」。

    参数：
        profit_day_cents: 当日盈亏（分）。
        prev_total_asset_cents: 前一交易日总资产（分）。

    返回：当日盈亏率（百分点），保留 4 位小数；分母非正时返回 0。

    异常：无（分母非正按 0 处理，不抛错）。

    副作用：无（纯计算）。
    """
    if prev_total_asset_cents <= 0:
        return Decimal(0).quantize(_RATIO_STEP)
    ratio = Decimal(profit_day_cents) / Decimal(prev_total_asset_cents) * 100
    return ratio.quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)


def sell_cost_deduction(held_qty: int, held_cost_cents: int, sell_qty: int) -> int:
    """算一次卖出应从持仓成本里扣掉多少分（契约 `ledger-write-contracts.md` §3.2）。

    功能：
        按持仓状态分两种情形，与 `account/settle.py` 落库时的实际做法**逐步一致**
        （那里清仓走 `DELETE`、部分卖出走 `_partial_holding`）：

        - **全仓卖出**（`sell_qty >= held_qty`）：扣掉**完整剩余成本**
          `held_cost_cents`。落库时该行直接删除，剩余成本归零，故扣减必须全额；
          若仍按均价乘股数算，末笔会因均价取整而留下几分钱残值，凭空多出盈亏。
        - **部分卖出**：`扣减 = ROUND_HALF_UP(cost_px × sell_qty)`，其中
          `cost_px = ROUND_HALF_UP(held_cost_cents / held_qty)` 取到**整数分**
          （与 `settle._CENT_STEP = Decimal(1)` 同刻度）。契约择「先取整单价再乘股数」
          而非按比例直算，是为避免两次取整。

        实测（`seed_20261204`，leftlong）：全仓口径算得已实现 `-2425779`，
        与 `golden_20261204.json` 全等；若改成对全仓也按均价乘股数，得 `-2425336`
        或 `-2414136`，两者都不等——故这两种反例不是可选项。

    参数：
        held_qty: 卖出前持有股数（`> 0`）。
        held_cost_cents: 卖出前持有成本总额（分）。
        sell_qty: 本次卖出股数（`> 0`，且不超过 `held_qty`）。

    返回：本次应扣减的成本（分），取值 `0 <= 扣减 <= held_cost_cents`。

    异常：
        ValueError: `held_qty <= 0` 或 `sell_qty <= 0`（流水本身有缺口，
            继续算只会把错悄悄带进盈亏）。

    副作用：无（纯计算）。
    """
    if held_qty <= 0:
        raise ValueError(f"卖出的持有股数必须为正，收到 {held_qty}")
    if sell_qty <= 0:
        raise ValueError(f"卖出股数必须为正，收到 {sell_qty}")
    if sell_qty >= held_qty:
        return held_cost_cents
    # 先取整到整数分单价，再乘股数：与 settle 的 _CENT_STEP = Decimal(1) 同刻度
    cost_px = (Decimal(held_cost_cents) / Decimal(held_qty)).quantize(
        _CENT_STEP, rounding=ROUND_HALF_UP
    )
    return int(
        (cost_px * Decimal(sell_qty)).quantize(_CENT_STEP, rounding=ROUND_HALF_UP)
    )


def replay_realized_cents(
    rows: list[dict[str, Any]], upto: str
) -> tuple[dict[str, tuple[int, int]], int]:
    """按成交流水重放，算已实现盈亏与截止日的剩余持仓（股数与成本）。

    功能：
        式②「总盈亏 = 已实现 + 浮盈」的两个分项原先根本不产出，本条补上。
        重放规则（全部来自流水，不读 `holding` 表）：

        - 买入：股数与成本总额分别累加；`cost_total_cents` 为 NULL 的**作废记录整行
          不计**（seed 里右长两笔作废成交金额列即 NULL，计入会把账带偏）。
        - 卖出：先按 `sell_cost_deduction` 扣成本，`已实现 += 净得 − 扣减`；
          `net_proceeds_cents` 为 NULL 的作废记录同样整行不计。
        - 卖到 0 股即出池（与 `trader_run.replay_holdings` 同一取舍）。

        **股数与成本同出一处**：两者一起返回，调用方算市值时直接用这里的股数，
        不必再调一次 `replay_holdings`——两处各算一遍就有分叉风险。
        **只算不取价**：剩余成本与股数是纯流水量，不含行情，故本函数结果与
        「有没有收盘价」无关；浮盈要取价，由调用方用市值减去剩余成本。

    参数：
        rows: 成交流水（行字典），须已按 `trade_date, id` 升序——重放对顺序敏感。
        upto: 重放截止日 `'YYYY-MM-DD'`（含当日）。

    返回：
        `(剩余持仓, 已实现盈亏)`：前者是 `代码 -> (股数, 成本总额（分）)`，
        只含股数仍为正的标的；后者是整数分，可正可负。

    异常：
        ValueError: 卖出股数超过当时持有（流水有缺口，见 `sell_cost_deduction`）。

    副作用：无（纯内存计算，不读写数据库）。
    """
    held: dict[str, tuple[int, int]] = {}
    realized = 0
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        code, qty = str(row["code"]), int(row["qty"])
        is_buy = str(row["side"]) == "买入"
        # 金额列 NULL 的是作废成交：既不动成本也不动现金，整行跳过
        amount = row.get("cost_total_cents" if is_buy else "net_proceeds_cents")
        if amount is None:
            continue
        old_qty, old_cost = held.get(code, (0, 0))
        if is_buy:
            held[code] = (old_qty + qty, old_cost + int(amount))
            continue
        if qty > old_qty:
            raise ValueError(
                f"卖出 {code} {qty} 股超过当时持有 {old_qty} 股，流水有缺口，拒绝出不平的账"
            )
        deduct = sell_cost_deduction(old_qty, old_cost, qty)
        realized += int(amount) - deduct
        remain = old_qty - qty
        if remain > 0:
            held[code] = (remain, old_cost - deduct)
        else:
            held.pop(code, None)
    return held, realized


def check_equations(payload: dict[str, Any]) -> None:
    """校验报告四等式，任一不平即抛 `GateFailure`。

    功能：
        四条逐项校验，全部**只在字段齐备时校验**——payload 里没给的项跳过，
        避免为了凑齐字段而在测试或早期阶段编造数字：
        ①总资产 = 现金 + 持仓市值；
        ②总盈亏 = 已实现盈亏 + 持仓浮盈；
        ③累计收益率 = 总资产 ÷ 本金 − 1；
        ④现金 = 本金 − Σ买入支出 + Σ卖出净得（需同时给出 buys_cents / sells_cents）。
        每条不平的报错消息都并列左右两侧原值与差额（`spec.md` FR-158 要求）。

    参数：
        payload: 四段数据字典，键名沿用 `data-model.md` 报告段。

    返回：无（校验通过即正常返回）。

    异常：
        GateFailure: 任一等式不平时抛出，消息点明是哪一条、两侧各多少、差多少分。

    副作用：无（只读入参）。
    """
    # ① 总资产 = 现金 + 持仓市值
    total = payload.get("total_asset_cents")
    cash = payload.get("cash_cents")
    market_value = payload.get("market_value_cents")
    if total is not None and cash is not None and market_value is not None:
        left = int(total)
        right = int(cash) + int(market_value)
        if left != right:
            raise GateFailure(
                f"式①总资产=现金+市值不成立：总资产={left} 现金+市值={right} 差额={left - right}（单位：分）"
            )
    # ② 总盈亏 = 已实现盈亏 + 持仓浮盈
    profit = payload.get("profit_cum_cents")
    realized = payload.get("realized_cents")
    unrealized = payload.get("unrealized_cents")
    if profit is not None and realized is not None and unrealized is not None:
        left = int(profit)
        right = int(realized) + int(unrealized)
        if left != right:
            raise GateFailure(
                f"式②总盈亏=已实现+浮盈不成立：总盈亏={left} 已实现+浮盈={right}"
                f" 差额={left - right}（单位：分）"
            )
    # ③ 累计收益率 = 总资产 ÷ 本金 − 1（分母恒为本金，不随总资产漂移）
    pct = payload.get("profit_cum_pct")
    if pct is not None and total is not None:
        expected = cumulative_return_pct(int(total))
        given = Decimal(str(pct)).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
        if given != expected:
            raise GateFailure(
                f"式③累计收益率不成立：报告值={given}% 按本金{config.PRINCIPAL_CENTS}分重算={expected}%"
                f" 差额={given - expected}（单位：百分点）"
            )
    # ④ 现金 = 本金 − Σ买入支出 + Σ卖出净得
    buys = payload.get("buys_cents")
    sells = payload.get("sells_cents")
    if cash is not None and buys is not None and sells is not None:
        expected_cash = cash_after_trades(
            config.PRINCIPAL_CENTS, [int(x) for x in buys], [int(x) for x in sells]
        )
        if int(cash) != expected_cash:
            raise GateFailure(
                f"式④现金=本金−Σ买入+Σ卖出不成立：现金={int(cash)} 按流水重算={expected_cash}"
                f" 差额={int(cash) - expected_cash}（单位：分）"
            )


def buy_budget_cents(amount_cents: int) -> int:
    """把买入成交额换算成含费总支出。

    功能：买入含费支出 = 成交额 × 1.0003（税为 0），与 `account/fees.py` 同源，
        本函数只是把"分"这一层包起来供流水汇总用。

    参数：
        amount_cents: 成交额（分）。

    返回：含费总支出（分）。

    异常：
        ValueError: 成交额为负时抛出。

    副作用：无（纯计算）。
    """
    if amount_cents < 0:
        raise ValueError(f"成交额不能为负，收到 {amount_cents} 分")
    total = buy_cost_total(Decimal(amount_cents) / Decimal(_CENTS_PER_YUAN))
    return int(
        (total * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )


def sell_income_cents(amount_cents: int) -> int:
    """把卖出成交额换算成扣费后净得。

    功能：净得 = 成交额 ×（1 − 0.0003 − 0.0005），与 `account/fees.py` 同源。

    参数：
        amount_cents: 成交额（分）。

    返回：净得（分）。

    异常：
        ValueError: 成交额为负时抛出。

    副作用：无（纯计算）。
    """
    if amount_cents < 0:
        raise ValueError(f"成交额不能为负，收到 {amount_cents} 分")
    net = sell_net_proceeds(Decimal(amount_cents) / Decimal(_CENTS_PER_YUAN))
    return int(
        (net * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
