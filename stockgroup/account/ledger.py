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

# 分到元的换算刻度：整数分 ÷ 100 得到元
_CENTS_PER_YUAN: int = 100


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
    return int((total * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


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
    return int((net * Decimal(_CENTS_PER_YUAN)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
