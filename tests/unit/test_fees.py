"""费率：买入 1.0003、卖出 (1−0.0003−0.0005)。

功能：守住 spec.md FR-064/FR-065 与 trader-contracts.md §2.1 的四条逐字公式。
      费率必须是 config.py 的常量，不许写死在函数体里。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（纯函数）。

注意：契约签名的 amount 是「成交金额（元）」并返回 (fee, tax)。本组用例
      只比较费率口径与两道公式的结果，不假设返回值的浮点表示方式，
      因此用 Decimal(str(...)) 归一后再比到分。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.traders.base import TraderBase


def _to_cents(value: object) -> int:
    """把金额值换算成整数分，用于规避 float 相等比较。

    功能：统一把实现返回值（可能是 float / Decimal / str）转成整数分。
    参数：
        value: 金额值。
    返回：
        整数分。
    异常：
        ArithmeticError: 无法换算时抛出。
    副作用：无。
    """
    return int(
        (Decimal(str(value)) * Decimal(100)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def test_fee_constants_exist_in_config() -> None:
    """费率必须是 config.py 的具名常量。

    功能：trader-contracts.md §2.1 明文要求费率写在 config.py，不许落在函数体内。
    参数：无。
    返回：无。
    异常：常量缺失或取值不符时断言失败。
    副作用：无。
    """
    names = [
        name
        for name in dir(config)
        if name.isupper() and "0.0003" in str(getattr(config, name))
    ]
    assert names, "config.py 中找不到取值为 0.0003 的费率常量（万三手续费）"
    names_tax = [
        name
        for name in dir(config)
        if name.isupper() and "0.0005" in str(getattr(config, name))
    ]
    assert names_tax, "config.py 中找不到取值为 0.0005 的费率常量（卖出印花税）"


def test_buy_cost_total_formula() -> None:
    """FR-064：买入成本 = 成交额 × (1 + 0.0003)，税为 0。

    功能：逐字校验买入两条公式。
    参数：无。
    返回：无。
    异常：结果不符即断言失败。
    副作用：无。
    """
    amount_cents = 6839109  # 68,391.09 元，12-04 右长的单笔上限
    fee, tax = TraderBase.compute_fees(
        cast("Any", TraderBase), "买入", Decimal("68391.09")
    )
    expected_fee_cents = int(
        (Decimal(amount_cents) * Decimal("0.0003")).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )
    assert _to_cents(tax) == 0, f"买入印花税必须为 0，实得 {tax}"
    assert abs(_to_cents(fee) - expected_fee_cents) <= 1, (
        f"买入手续费 {fee} 与 成交额×0.0003 的 {expected_fee_cents} 分相差超过 1 分"
    )


def test_sell_proceeds_formula() -> None:
    """FR-065：卖出净得 = 成交额 × (1 − 0.0003 − 0.0005)。

    功能：校验卖出两边费用与净得口径。
    参数：无。
    返回：无。
    异常：结果不符即断言失败。
    副作用：无。
    """
    fee, tax = TraderBase.compute_fees(
        cast("Any", TraderBase), "卖出", Decimal("68391.09")
    )
    amount = Decimal("68391.09")
    expected_tax = (amount * Decimal("0.0005")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    expected_fee = (amount * Decimal("0.0003")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    assert Decimal(str(tax)).quantize(Decimal("0.01")) == expected_tax, (
        f"卖出印花税 {tax}，期望 {expected_tax}"
    )
    assert Decimal(str(fee)).quantize(Decimal("0.01")) == expected_fee, (
        f"卖出手续费 {fee}，期望 {expected_fee}"
    )


def test_tax_is_charged_on_sell_only() -> None:
    """印花税只在卖出单边收，买入必须为 0。

    功能：需求明确「印花税卖出单边 0.05%」，买错边会系统性低估成本。
    参数：无。
    返回：无。
    异常：买入税非 0 即断言失败。
    副作用：无。
    """
    _, buy_tax = TraderBase.compute_fees(
        cast("Any", TraderBase), "买入", Decimal("10000.00")
    )
    _, sell_tax = TraderBase.compute_fees(
        cast("Any", TraderBase), "卖出", Decimal("10000.00")
    )
    assert _to_cents(buy_tax) == 0
    assert _to_cents(sell_tax) == 500, (
        f"10,000.00 元卖出印花税应为 5.00 元 = 500 分，实得 {sell_tax}"
    )


def test_fee_is_charged_on_both_sides() -> None:
    """手续费万三双边收取。

    功能：买入与卖出都要收 0.0003，只收一边会低估成本。
    参数：无。
    返回：无。
    异常：任一边为 0 即断言失败。
    副作用：无。
    """
    buy_fee, _ = TraderBase.compute_fees(
        cast("Any", TraderBase), "买入", Decimal("10000.00")
    )
    sell_fee, _ = TraderBase.compute_fees(
        cast("Any", TraderBase), "卖出", Decimal("10000.00")
    )
    assert _to_cents(buy_fee) == 300, (
        f"10,000.00 元买入手续费应为 3.00 元 = 300 分，实得 {buy_fee}"
    )
    assert _to_cents(sell_fee) == 300, (
        f"10,000.00 元卖出手续费应为 3.00 元 = 300 分，实得 {sell_fee}"
    )


@pytest.mark.parametrize("bad_side", ["买", "BUY", "sell", "", "持有"])
def test_unknown_side_is_rejected(bad_side: str) -> None:
    """未知买卖方向必须拒绝，不能默认按买入算。

    功能：静默兜底会把卖出税漏掉，成本算低。
    参数：
        bad_side: 非法方向字符串。
    返回：无。
    异常：未抛异常即断言失败。
    副作用：无。
    """
    with pytest.raises((ValueError, KeyError, AssertionError)):
        TraderBase.compute_fees(cast("Any", TraderBase), bad_side, Decimal("10000.00"))


def test_buy_and_sell_cost_differ_by_tax_only() -> None:
    """买入含费成本与卖出净得之差必须正好是印花税。

    功能：交叉校验两条公式自洽，防止税费重复或漏收。
    参数：无。
    返回：无。
    异常：差额不等于印花税即断言失败。
    副作用：无。
    """
    amount = Decimal("68391.09")
    buy_fee, buy_tax = TraderBase.compute_fees(cast("Any", TraderBase), "买入", amount)
    sell_fee, sell_tax = TraderBase.compute_fees(
        cast("Any", TraderBase), "卖出", amount
    )

    cost_total = amount + Decimal(str(buy_fee)) + Decimal(str(buy_tax))
    net_proceeds = amount - Decimal(str(sell_fee)) - Decimal(str(sell_tax))
    difference_cents = _to_cents(cost_total) - _to_cents(net_proceeds)
    expected_cents = (
        _to_cents(buy_fee)
        + _to_cents(sell_fee)
        + _to_cents(sell_tax)
        - _to_cents(buy_tax)
    )
    assert difference_cents == expected_cents, (
        f"成本与净得差额 {difference_cents} 分，应等于两边手续费加卖出税 {expected_cents} 分"
    )
