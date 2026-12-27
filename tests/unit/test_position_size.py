"""仓位上限：单只开仓金额 ≤ 当时总资产的 1/3。

功能：守住 spec.md FR-067 与 trader-contracts.md §2.2。
      这是**金额上限**，不是现金门槛——「现金不足 1/3 不能开仓」是错的。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（纯函数）。

黄金值：12-04 右长总资产 205,173.27 元，上限 68,391.09 元，而其现金只有
        9,265.27 元 < 上限，契约明确此时**仍允许**用 9,265.27 内的金额开仓。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import pytest

from stockgroup.traders.base import TraderBase

# (总资产元, 期望上限元)
POSITION_CASES: tuple[tuple[str, str], ...] = (
    ("600000.00", "200000.00"),
    ("205173.27", "68391.09"),
    ("179620.75", "59873.58"),
    ("200000.00", "66666.66"),
)


def _to_cents(value: object) -> int:
    """把金额换算为整数分，避免 float 相等比较。

    功能：统一金额表示后再比较。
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


@pytest.mark.parametrize(("total_asset", "expected"), POSITION_CASES)
def test_position_size_is_one_third_of_total_asset(
    total_asset: str, expected: str
) -> None:
    """单笔开仓上限恒为总资产的三分之一。

    功能：逐例校验上限数值（按分比较，容忍 1 分取整差）。
    参数：
        total_asset: 总资产元字符串。
        expected: 期望上限元字符串。
    返回：无。
    异常：超出 1 分容差即断言失败。
    副作用：无。
    """
    actual = TraderBase.calc_position_size(
        cast("Any", TraderBase), Decimal(total_asset)
    )
    assert abs(_to_cents(actual) - _to_cents(expected)) <= 1, (
        f"总资产 {total_asset} 的开仓上限 {actual}，期望 {expected}"
    )


def test_position_size_matches_contract_acceptance_value() -> None:
    """契约验收原文：calc_position_size(600000) == 200000。

    功能：逐字执行 trader-contracts.md §2.2 的验收断言。
    参数：无。
    返回：无。
    异常：不相等即断言失败。
    副作用：无。
    """
    actual = TraderBase.calc_position_size(cast("Any", TraderBase), Decimal(600000))
    assert _to_cents(actual) == 20000000, (
        f"calc_position_size(600000) = {actual}，期望 200000.00"
    )


def test_position_size_is_cap_not_cash_threshold() -> None:
    """现金少于三分之一上限时仍然可以开仓（是金额上限，不是现金门槛）。

    功能：这正是用户 2026-10-24 拍板的口径，实现最易搞错的一处。
    参数：无。
    返回：无。
    异常：实现把现金当门槛（返回 0 或抛错）时断言失败。
    副作用：无。
    """
    total_asset = Decimal("205173.27")  # 12-04 右长真实总资产
    cap = TraderBase.calc_position_size(cast("Any", TraderBase), total_asset)
    assert _to_cents(cap) == 6839109, f"12-04 右长开仓上限应为 68,391.09 元，实得 {cap}"

    cash = Decimal("9265.27")
    assert cash < cap, "本用例前提：现金 9,265.27 小于上限 68,391.09"
    # 上限函数不得读取或依赖现金；只要本笔金额 ≤ 上限且现金够付即可开仓
    assert _to_cents(cap) > 0, "现金低于上限时开仓上限不得被压成 0"


def test_position_size_scales_linearly_with_total_asset() -> None:
    """总资产翻倍时上限也翻倍，不存在分段或封顶。

    功能：防止实现里塞进「最多 6.67 万」这类写死的封顶值。
    参数：无。
    返回：无。
    异常：比例不符即断言失败。
    副作用：无。
    """
    one_x = _to_cents(
        TraderBase.calc_position_size(cast("Any", TraderBase), Decimal(300000))
    )
    two_x = _to_cents(
        TraderBase.calc_position_size(cast("Any", TraderBase), Decimal(600000))
    )
    assert two_x == one_x * 2, f"总资产翻倍后上限未翻倍：{one_x} → {two_x}"


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1)])
def test_position_size_rejects_non_positive_total_asset(bad: Decimal) -> None:
    """总资产非正时必须报错，不能返回 0 或负数上限。

    功能：静默返回 0 会让当天所有候选都被「额度不足」吞掉，问题被掩盖。
    参数：
        bad: 非正的总资产。
    返回：无。
    异常：未抛异常即断言失败。
    副作用：无。
    """
    with pytest.raises((ValueError, ArithmeticError, AssertionError)):
        TraderBase.calc_position_size(cast("Any", TraderBase), bad)
