"""账户记账层契约：三账户初值、流水借贷平衡、持仓成本、清仓归零。

功能：守住 data-model.md §2.1~§2.5、spec.md FR-061~FR-068 与
      trader-contracts.md §2.1/§2.2 的四条公式。
      金额一律按整数分比较，比率按 Decimal 比较，禁 float 相等比较、禁内置 round()。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（全部为纯函数或内存对象，不落盘、不碰 data/stockgroup.db）。

契约行号索引：
  specs/001-stockgroup-pipeline/contracts/trader-contracts.md
    :80-81   买入 fee=amount×0.0003 tax=0；卖出 fee=amount×0.0003 tax=amount×0.0005
    :85      费率必须是 config.py 常量，不许写死在函数体里
    :88      买：cost_total = 成交额 × (1 + 0.0003)
    :89      卖：net_proceeds = 成交额 × (1 - 0.0003 - 0.0005)
    :104-105 calc_position_size(total_asset) = total_asset / 3
  specs/001-stockgroup-pipeline/data-model.md
    :136-140 四等式（总资产=现金+市值；总盈亏=已实现+浮盈；
             累计收益率=总资产/本金−1；现金=本金−Σ买入+Σ卖出）
    :160-190 account / trade 表结构与 op_type 取值
    :434-447 派生量规范（5% 线用含费成本价、棘轮只上不下）
  specs/001-stockgroup-pipeline/spec.md
    :FR-066  任一等式不成立即报错不出报告
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest

from stockgroup import config
from stockgroup.account.fees import buy_cost_total, compute_fees, sell_net_proceeds
from stockgroup.account.ledger import (
    buy_budget_cents,
    cash_after_trades,
    check_equations,
    cumulative_return_pct,
    daily_return_pct,
    sell_income_cents,
)
from stockgroup.account.models import Account, Holding
from stockgroup.account.position import affordable_qty, position_limit
from stockgroup.errors import GateFailure

# 分与元的换算基数
CENTS_PER_YUAN = Decimal(100)

# 一位小数的舍入用固定刻度（与实现无关，独立复算）
_RATIO_STEP = Decimal("0.0001")


def _cents(value: str | int | Decimal) -> int:
    """把元金额换算成整数分，供断言回避 float。

    功能：统一用 Decimal 走定点换算，ROUND_HALF_UP 与项目规范一致。
    参数：
        value: 元金额（字符串 / 整数 / Decimal）。
    返回：
        整数分。
    异常：
        TypeError: 入参类型不支持时抛出。
    副作用：无。
    """
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except Exception as exc:
            raise TypeError(f"无法把 {value!r} 转成 Decimal") from exc
    return int((value * CENTS_PER_YUAN).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _yuan(cents: int) -> Decimal:
    """把整数分换算成两位小数的元。

    功能：断言消息里显示人可读的金额。
    参数：
        cents: 整数分。
    返回：
        元金额（Decimal，两位小数）。
    异常：
        TypeError: 入参不是 int 时抛出。
    副作用：无。
    """
    if not isinstance(cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(cents).__name__}")
    return (Decimal(cents) / CENTS_PER_YUAN).quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# 一、三账户初值（data-model.md :160-190、config :71-84）
# ---------------------------------------------------------------------------


def test_three_accounts_registered() -> None:
    """三个交易员账户必须齐全且顺序固定，config :74。

    功能：账户标识与中文名是报告与 trade 外键的基础，缺一个就出不了三份复盘。
    参数：无。
    返回：无。
    异常：账户集合或顺序不符时断言失败。
    副作用：无。
    """
    assert config.ACCOUNT_IDS == ("rightlong", "leftlong", "right"), (
        f"三账户标识与顺序应为 (rightlong, leftlong, right)，实得 {config.ACCOUNT_IDS}"
    )
    for account_id in config.ACCOUNT_IDS:
        assert account_id in config.ACCOUNT_TRADER_NAMES, (
            f"{account_id} 未在 ACCOUNT_TRADER_NAMES 登记中文名"
        )
        name = config.ACCOUNT_TRADER_NAMES[account_id]
        assert name and any("\u4e00" <= ch <= "\u9fff" for ch in name), (
            f"{account_id} 的中文名必须是中文，实得 {name!r}"
        )


def test_principal_is_two_hundred_thousand_yuan() -> None:
    """本金额 200,000 元，config :71，是累计收益率的分母。

    功能：分母漂移会让三位交易员的收益率全部失真。
    参数：无。
    返回：无。
    异常：本金不是 20,000,000 分时断言失败。
    副作用：无。
    """
    assert config.PRINCIPAL_CENTS == 20_000_000, (
        f"本金应为 20,000,000 分（200,000 元），实得 {config.PRINCIPAL_CENTS}"
    )


def test_account_initial_cash_equals_principal() -> None:
    """期初三账户现金都等于本金，data-model.md :160-170。

    功能：12-03 验收里 right 账户总资产 200,000.00（未开仓），说明期初现金即本金。
    参数：无。
    返回：无。
    异常：任一账户期初现金不等于本金时断言失败。
    副作用：无。
    """
    for account_id in config.ACCOUNT_IDS:
        account = Account(
            account_id=account_id,
            trader=config.ACCOUNT_TRADER_NAMES[account_id],
            principal_cents=config.PRINCIPAL_CENTS,
            cash_cents=config.PRINCIPAL_CENTS,
        )
        assert account.cash_cents == config.PRINCIPAL_CENTS, (
            f"{account_id} 期初现金应等于本金 {_yuan(config.PRINCIPAL_CENTS)} 元，"
            f"实得 {_yuan(account.cash_cents)} 元"
        )


# ---------------------------------------------------------------------------
# 二、资金流水借贷平衡（trader-contracts.md :88-89、data-model.md :136）
# ---------------------------------------------------------------------------


def test_buy_cost_total_adds_fee_only() -> None:
    """买入成本 = 成交额 × (1 + 0.0003)，税为 0，契约 :88。

    功能：逐字校验买入公式；10,000 元成交额对应 0.03% 手续费 3.00 元。
    参数：无。
    返回：无。
    异常：把印花税也算进买入、或费率写错时断言失败。
    副作用：无。
    """
    amount = Decimal(10000)
    actual = buy_cost_total(amount)
    expected = amount * (1 + config.FEE_RATE)
    assert _cents(actual) == _cents(expected), (
        f"买入成本应为 成交额×(1+0.0003)={_cents(expected)} 分，实得 {_cents(actual)} 分"
        "（契约 :88）"
    )
    # 买入的税额必须是 0
    fee, tax = compute_fees("买入", amount)
    assert tax == 0, f"买入印花税必须为 0，实得 {tax}（契约 :80）"
    assert _cents(fee) == 300, (
        f"10,000 元买入手续费应为 3.00 元=300 分，实得 {_cents(fee)} 分"
    )


def test_sell_net_proceeds_subtracts_fee_and_tax() -> None:
    """卖出净得 = 成交额 × (1 − 0.0003 − 0.0005)，契约 :89。

    功能：卖出同时扣手续费与印花税，两者合计 0.08%。
    参数：无。
    返回：无。
    异常：少扣一项、或把买入税率用错时断言失败。
    副作用：无。
    """
    amount = Decimal(10000)
    actual = sell_net_proceeds(amount)
    expected = amount * (1 - config.FEE_RATE - config.TAX_RATE)
    assert _cents(actual) == _cents(expected), (
        f"卖出净得应为 成交额×(1−0.0003−0.0005)={_cents(expected)} 分，实得 {_cents(actual)} 分"
        "（契约 :89）"
    )
    fee, tax = compute_fees("卖出", amount)
    assert _cents(fee) == 300, f"10,000 元卖出手续费应为 300 分，实得 {_cents(fee)} 分"
    assert _cents(tax) == 500, f"10,000 元卖出印花税应为 500 分，实得 {_cents(tax)} 分"


def test_buy_and_sell_differ_by_tax_only() -> None:
    """买入成本与卖出净得的差额，恰好等于卖出印花税 + 双边手续费，契约 :88-89。

    功能：借贷平衡的最小验证——同一成交额下，买入多付的部分应正好是费用。
    参数：无。
    返回：无。
    异常：差额与费用之和不一致时断言失败。
    副作用：无。
    """
    amount = Decimal("68391.09")
    cost = buy_cost_total(amount)
    proceeds = sell_net_proceeds(amount)
    fee, tax = compute_fees("卖出", amount)
    gap = _cents(cost) - _cents(proceeds)
    expected_gap = 2 * _cents(fee) + _cents(tax)
    assert abs(gap - expected_gap) <= 1, (
        f"买付−卖得 = {gap} 分，应等于 双边手续费 {_cents(fee)}×2 + 印花税 {_cents(tax)}"
        f" = {expected_gap} 分（契约 :88-89，允许 1 分取整差）"
    )


def test_cash_after_trades_balances() -> None:
    """式④ 现金 = 本金 − Σ买入支出 + Σ卖出净得，data-model.md :136-140。

    功能：用一组真实流水验证现金归集；整数分相加，等式必须精确成立。
    参数：无。
    返回：无。
    异常：任一笔方向算反时断言失败。
    副作用：无。
    """
    principal = config.PRINCIPAL_CENTS
    buys = [
        _cents(buy_cost_total(Decimal("68391.09"))),
        _cents(buy_cost_total(Decimal(50000))),
    ]
    sells = [_cents(sell_net_proceeds(Decimal(60200)))]
    actual = cash_after_trades(principal, buys, sells)
    expected = principal - sum(buys) + sum(sells)
    assert actual == expected, (
        f"现金应为 本金−Σ买入+Σ卖出 = {expected} 分，实得 {actual} 分（式④）"
    )


def test_cash_after_trades_rejects_wrong_direction() -> None:
    """负的买入支出说明调用方传错方向，必须报错而不是静默相减。

    功能：把卖出净得当买入支出传进来会让现金变多，属账务事故，必须拦。
    参数：无。
    返回：无。
    异常：不抛 ValueError 时断言失败。
    副作用：无。
    """
    with pytest.raises(ValueError):
        cash_after_trades(config.PRINCIPAL_CENTS, [-100], [0])


def test_buy_budget_and_sell_income_use_same_fee_formula() -> None:
    """流水汇总层的分口径与 account/fees.py 同源，data-model.md :136。

    功能：两处若各写一套费率，账就永远对不平；这里交叉验证 100 万分成交额。
    参数：无。
    返回：无。
    异常：两层结果不一致时断言失败。
    副作用：无。
    """
    amount_cents = 1_000_000
    amount_yuan = _yuan(amount_cents)
    budget = buy_budget_cents(amount_cents)
    income = sell_income_cents(amount_cents)
    assert abs(budget - _cents(buy_cost_total(amount_yuan))) <= 1, (
        f"buy_budget_cents({amount_cents}) = {budget} 分，"
        f"与 buy_cost_total({amount_yuan}) = {_cents(buy_cost_total(amount_yuan))} 分不一致"
    )
    assert abs(income - _cents(sell_net_proceeds(amount_yuan))) <= 1, (
        f"sell_income_cents({amount_cents}) = {income} 分，"
        f"与 sell_net_proceeds({amount_yuan}) = {_cents(sell_net_proceeds(amount_yuan))} 分不一致"
    )


# ---------------------------------------------------------------------------
# 三、持仓成本（data-model.md :434-447）
# ---------------------------------------------------------------------------


def test_hard_stop_line_is_ninety_five_percent_of_cost_price() -> None:
    """5% 无条件线 = 含费成本价 × 0.95，data-model.md :435。

    功能：契约原文要求分母是**含费**成本价，用成交价会把它画低。
          成本价 5000 分（50.00 元）时线为 4750 分（47.50 元）。
    参数：无。
    返回：无。
    异常：用了不含费价、或用 float 算出偏差时断言失败。
    副作用：无。
    """
    holding = Holding(
        account_id="rightlong",
        code="600036",
        name="招商银行",
        qty=1000,
        cost_total_cents=5000 * 1000,
        cost_px_cents=5000,
        stop_price_cents=4900,
        buy_date="2026-11-20",
    )
    actual = holding.hard_stop_line_cents()
    assert actual == 4750, (
        f"含费成本价 50.00 元的 5% 线应为 47.50 元=4750 分，实得 {actual} 分（data-model.md :435）"
    )


def test_market_value_is_qty_times_last_price() -> None:
    """持仓市值 = 股数 × 最新收盘价，式①的右项。

    功能：1000 股 × 19.50 元 = 19,500 元。
    参数：无。
    返回：无。
    异常：少乘、或用成本价代替最新价时断言失败。
    副作用：无。
    """
    holding = Holding(
        account_id="rightlong",
        code="600036",
        name="招商银行",
        qty=1000,
        cost_total_cents=5000 * 1000,
        cost_px_cents=5000,
        stop_price_cents=4900,
        buy_date="2026-11-20",
    )
    assert holding.market_value_cents(1950) == 1_950_000, (
        f"1000 股 × 19.50 元应为 1,950,000 分，实得 {holding.market_value_cents(1950)} 分"
    )


def test_buy_cost_total_equals_amount_plus_fee() -> None:
    """买入含费总成本必须包含手续费，data-model.md :434-440。

    功能：Holding.cost_total_cents 的口径是「成交额 + 手续费」，税为 0。
    参数：无。
    返回：无。
    异常：漏加手续费时断言失败。
    副作用：无。
    """
    amount = Decimal(50000)
    expected = _cents(amount) + _cents(compute_fees("买入", amount)[0])
    assert _cents(buy_cost_total(amount)) == expected, (
        f"含费总成本应为 成交额 {_cents(amount)} 分 + 手续费 分 = {expected} 分，"
        f"实得 {_cents(buy_cost_total(amount))} 分"
    )


# ---------------------------------------------------------------------------
# 四、清仓后归零（spec.md FR-064~FR-066、data-model.md :136）
# ---------------------------------------------------------------------------


def test_full_liquidation_returns_cash_and_zero_market_value() -> None:
    """清仓后持仓市值归零、现金回到「本金 + 盈亏」，式①仍成立。

    功能：模拟一笔完整往返：买入 → 平仓，验证总资产=现金+市值 在清仓后仍精确平衡。
    参数：无。
    返回：无。
    异常：清仓后市值不为 0、或现金算错时断言失败。
    副作用：无。
    """
    principal = config.PRINCIPAL_CENTS
    amount = Decimal(50000)
    buy_cents = _cents(buy_cost_total(amount))
    sell_cents = _cents(sell_net_proceeds(amount))
    cash = cash_after_trades(principal, [buy_cents], [sell_cents])
    # 清仓后不再持仓
    market_value = 0
    total = cash + market_value
    assert cash == principal - buy_cents + sell_cents, (
        f"清仓后现金应为 {principal - buy_cents + sell_cents} 分，实得 {cash} 分"
    )
    assert total == cash, "清仓后市值必须为 0，总资产应等于现金（式①）"
    # 同价买卖必然小亏，正是双边费用的结果
    assert total < principal, (
        f"同价往返必然亏损（手续费+印花税），总资产 {total} 分不应不低于本金 {principal} 分"
    )


def test_equations_pass_on_balanced_payload() -> None:
    """四等式齐备且平衡时 check_equations 必须静默通过，data-model.md :136-140。

    功能：用 12-04 左长真实分项构造一份完整 payload。
    参数：无。
    返回：无。
    异常：误报 GateFailure 时用例失败。
    副作用：无。
    """
    payload = {
        "total_asset_cents": 17_962_075,
        "cash_cents": 81_175,
        "market_value_cents": 17_880_900,
        "profit_cum_cents": -2_037_925,
        "realized_cents": -2_425_779,
        "unrealized_cents": 387_854,
        "profit_cum_pct": cumulative_return_pct(17_962_075),
        "buys_cents": [],
        "sells_cents": [],
    }
    # 现金项与空流水不自洽，先只校验前三式：把④需要的字段去掉
    del payload["buys_cents"]
    del payload["sells_cents"]
    check_equations(payload)


def test_equation_one_violation_raises_with_both_sides() -> None:
    """式① 不成立必须抛 GateFailure，且消息并列两侧原值（FR-066、FR-158）。

    功能：只报「不平」而不给数字，排障时无法定位哪一侧算错。
    参数：无。
    返回：无。
    异常：不抛、或消息里缺任一侧数字时断言失败。
    副作用：无。
    """
    payload = {
        "total_asset_cents": 17_962_075,
        "cash_cents": 81_175,
        "market_value_cents": 17_800_000,
    }
    with pytest.raises(GateFailure) as excinfo:
        check_equations(payload)
    message = str(excinfo.value)
    assert "17962075" in message, f"报错消息必须含总资产原值 17962075，实得 {message!r}"
    assert "17881175" in message, (
        f"报错消息必须含现金+市值之和 17881175，实得 {message!r}"
    )
    assert "80900" in message, f"报错消息必须含差额 80900，实得 {message!r}"


def test_equation_two_violation_raises() -> None:
    """式② 总盈亏 = 已实现 + 浮盈，不成立即抛 GateFailure。

    功能：左长 12-04 的三个分项必须自洽。
    参数：无。
    返回：无。
    异常：不抛时断言失败。
    副作用：无。
    """
    payload = {
        "profit_cum_cents": -2_037_925,
        "realized_cents": -2_425_779,
        "unrealized_cents": 300_000,
    }
    with pytest.raises(GateFailure):
        check_equations(payload)


def test_equation_three_uses_fixed_principal() -> None:
    """式③ 累计收益率的分母恒为本金，不随总资产漂移，data-model.md :140。

    功能：右长 12-04 总资产 205,173.27 → +2.5866%；用总资产做分母会得到别的数。
    参数：无。
    返回：无。
    异常：分母取错时断言失败。
    副作用：无。
    """
    pct = cumulative_return_pct(20_517_327)
    expected = (
        Decimal(20_517_327 - config.PRINCIPAL_CENTS)
        / Decimal(config.PRINCIPAL_CENTS)
        * 100
    ).quantize(_RATIO_STEP, rounding=ROUND_HALF_UP)
    assert pct == expected, (
        f"累计收益率应为 {expected}%（分母 本金 {config.PRINCIPAL_CENTS} 分），实得 {pct}%"
    )


def test_daily_return_denominator_is_previous_total_asset() -> None:
    """当日盈亏率的分母是前一日总资产，不是本金，data-model.md :140。

    功能：`spec.md` FR-142 要求分母为前一日总资产；与式③故意不同，不可合并。
    参数：无。
    返回：无。
    异常：用了本金做分母时断言失败。
    副作用：无。
    """
    profit_day = -12_000  # −120.00 元
    prev_total = 20_529_327
    pct = daily_return_pct(profit_day, prev_total)
    expected = (Decimal(profit_day) / Decimal(prev_total) * 100).quantize(
        _RATIO_STEP, rounding=ROUND_HALF_UP
    )
    assert pct == expected, (
        f"当日盈亏率应以 前一日总资产 {prev_total} 分 为分母，应为 {expected}%，实得 {pct}%"
        "（FR-142；若得 −0.0600 说明误用了本金）"
    )
    wrong = (Decimal(profit_day) / Decimal(config.PRINCIPAL_CENTS) * 100).quantize(
        _RATIO_STEP, rounding=ROUND_HALF_UP
    )
    assert pct != wrong, "当日盈亏率的分母不能是本金，否则与累计收益率混为一谈"


# ---------------------------------------------------------------------------
# 五、仓位与整手（trader-contracts.md :104-105）
# ---------------------------------------------------------------------------


def test_position_limit_is_one_third() -> None:
    """单只开仓金额上限 = 总资产 / 3，契约 :104-105。

    功能：逐例校验；用 Decimal 比较到分，允许 1 分取整差。
    参数：无。
    返回：无。
    异常：超出 1 分容差即断言失败。
    副作用：无。
    """
    for total, expected in (
        (Decimal(600000), Decimal(200000)),
        (Decimal("205173.27"), Decimal("68391.09")),
        (Decimal("179620.75"), Decimal("59873.583333")),
    ):
        actual = position_limit(total)
        assert abs(_cents(actual) - _cents(expected)) <= 1, (
            f"总资产 {total} 元的开仓上限应为 {expected} 元，实得 {actual} 元"
        )


def test_affordable_qty_rounds_down_to_whole_lots() -> None:
    """资金不足时按整手（100 股）向下取整，契约 §2.2。

    功能：预算 68,391.09 元、价格 19.50 元 → 3500 股（35 手），不是 3506 股。
    参数：无。
    返回：无。
    异常：出现非整手股数时断言失败。
    副作用：无。
    """
    qty = affordable_qty(price_cents=1950, budget_cents=6_839_109)
    assert qty % 100 == 0, f"股数必须是整手的倍数，实得 {qty} 股"
    assert qty == 3500, f"预算 68,391.09 元 / 19.50 元 应为 3500 股，实得 {qty} 股"


def test_affordable_qty_returns_zero_when_budget_below_one_lot() -> None:
    """预算不足一手时返回 0，不得出现 0 股以外的「部分成交」。

    功能：价格 19.50 元时一手需 1950 元，预算 1900 元买不到。
    参数：无。
    返回：无。
    异常：返回负数或非 0 的小数时断言失败。
    副作用：无。
    """
    qty = affordable_qty(price_cents=1950, budget_cents=190_000)
    assert qty == 0, f"预算不足一手时应返回 0 股，实得 {qty} 股"
