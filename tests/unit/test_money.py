"""金额换算：元与整数分的唯一换算层。

功能：守住「金额只整数分」（规范 1.6 与 3.2-11）以及 data-model.md §5.1 给出的
      唯一实现 `yuan_to_cents` / `cents_to_yuan`。禁用 float 直乘，禁用内置 round()。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（纯函数）。

依据：data-model.md §5.1 第 467~510 行；规范 v1.1 §3.2-11。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest

from stockgroup.data.money import CENTS_PER_YUAN, cents_to_yuan, yuan_to_cents

# (元字符串, 期望整数分)：全部取自契约与真实交付值
YUAN_TO_CENTS_CASES: tuple[tuple[str, int], ...] = (
    ("205173.27", 20517327),
    ("9265.27", 926527),
    ("195908.00", 19590800),
    ("200000.00", 20000000),
    ("0.01", 1),
    ("0.00", 0),
    ("-20379.25", -2037925),
    ("3140.055", 314006),  # 三位小数：0.005 按 ROUND_HALF_UP 进位
    ("1.005", 101),  # float 直乘会得 100，Decimal 才对
    ("2.675", 268),  # 经典 float 陷阱
)


def test_cents_per_yuan_constant_is_hundred() -> None:
    """换算乘数必须是具名常量 100，不是散落的魔法数。

    功能：data-model.md §5.1 要求乘数写成常量 CENTS_PER_YUAN。
    参数：无。
    返回：无。
    异常：常量缺失或不为 100 时断言失败。
    副作用：无。
    """
    assert CENTS_PER_YUAN == 100


@pytest.mark.parametrize(("yuan", "expected_cents"), YUAN_TO_CENTS_CASES)
def test_yuan_to_cents_returns_int_cents(yuan: str, expected_cents: int) -> None:
    """元金额必须换算成精确的整数分。

    功能：逐例校验换算结果与类型，重点是 float 陷阱样本。
    参数：
        yuan: 元金额字符串。
        expected_cents: 期望的整数分。
    返回：无。
    异常：结果不符或不是 int 时断言失败。
    副作用：无。
    """
    actual = yuan_to_cents(yuan)
    assert isinstance(actual, int), (
        f"yuan_to_cents 必须返回 int，收到 {type(actual).__name__}"
    )
    assert actual == expected_cents, (
        f"yuan_to_cents({yuan!r}) = {actual}，期望 {expected_cents}"
    )


def test_yuan_to_cents_accepts_decimal_and_float_inputs() -> None:
    """入参允许 str / float / Decimal 三种类型。

    功能：契约签名是 `str | float | Decimal`，三种都要能算对。
    参数：无。
    返回：无。
    异常：任一类型结果不符即断言失败。
    副作用：无。
    """
    assert yuan_to_cents(Decimal("205173.27")) == 20517327
    assert yuan_to_cents(205173.27) == 20517327
    assert yuan_to_cents("205173.27") == 20517327


@pytest.mark.parametrize("bad", ["", "abc", None])
def test_yuan_to_cents_rejects_unparsable_input(bad: object) -> None:
    """无法解析的入参必须抛异常，不能静默当 0。

    功能：空值或非数字混进流水线会把资产算成 0 且门禁全绿，必须炸出来。
    参数：
        bad: 非法入参。
    返回：无。
    异常：未抛异常即断言失败。
    副作用：无。
    """
    with pytest.raises((ValueError, ArithmeticError, TypeError)):
        yuan_to_cents(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(("yuan", "expected_cents"), YUAN_TO_CENTS_CASES)
def test_cents_to_yuan_is_inverse_of_yuan_to_cents(
    yuan: str, expected_cents: int
) -> None:
    """分转元必须是元转分的逆运算，且保留两位小数。

    功能：两个方向的换算必须自洽，否则报告金额与库内金额会对不上。
    参数：
        yuan: 元金额字符串。
        expected_cents: 整数分。
    返回：无。
    异常：往返不等或类型不是 Decimal 时断言失败。
    副作用：无。
    """
    actual = cents_to_yuan(expected_cents)
    assert isinstance(actual, Decimal), (
        f"cents_to_yuan 必须返回 Decimal，收到 {type(actual).__name__}"
    )
    # 期望侧必须显式给 ROUND_HALF_UP：Decimal.quantize 默认走 ROUND_HALF_EVEN（银行家舍入），
    # 会把 1.005 舍成 1.00，与契约要求的 ROUND_HALF_UP（1.01）不一致，导致正确的实现被判失败。
    assert actual == Decimal(yuan).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), (
        f"cents_to_yuan({expected_cents}) = {actual}，期望 {yuan}"
    )


@pytest.mark.parametrize("bad", [205173.27, "205173", None, Decimal(1)])
def test_cents_to_yuan_rejects_non_int(bad: object) -> None:
    """分转元的入参必须是 int，float 必须被拒绝。

    功能：float 传入会静默丢精度，契约要求非 int 抛 TypeError。
    参数：
        bad: 非法入参。
    返回：无。
    异常：未抛 TypeError 即断言失败。
    副作用：无。
    """
    with pytest.raises(TypeError):
        cents_to_yuan(bad)  # type: ignore[arg-type]


def test_cents_round_trip_over_real_delivery_values() -> None:
    """12-04 交付里全部金额往返换算必须逐分相等。

    功能：用真实交付值做一次往返，防止阈值附近出现 1 分漂移。
    参数：无。
    返回：无。
    异常：任一分之差不符即断言失败。
    副作用：无。
    """
    delivered_cents = (
        20517327,
        926527,
        19590800,
        17962075,
        81175,
        17880900,
        58479402,
        21007702,
        37471700,
    )
    for amount_cents in delivered_cents:
        assert yuan_to_cents(str(cents_to_yuan(amount_cents))) == amount_cents, (
            f"{amount_cents} 分往返换算后不再相等"
        )
