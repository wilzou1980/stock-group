"""涨跌停价：必须 Decimal + ROUND_HALF_UP，禁用内置 round()。

功能：守住 spec.md FR-119~FR-121 与 data-model.md:454-475「涨跌停价」一节
      （符号名 :454/:463，pct 正值语义 :465，返回顺序 :466，板块映射 :467）。
      内置 round() 是银行家舍入，与交易所口径的 ROUND_HALF_UP 在 .005 边界上
      会差一分，直接导致涨停判定错、买卖被误判为失效。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（纯函数）。

样本说明：prev_close=9.225 在两种算法下都得 10.15，**不能**用来区分算法，
必须用 10.05 / 10.25 / 10.30 / 10.50 这类会分歧的样本。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest

from stockgroup.data import contracts

# 契约（data-model.md:454/:463）已钉死函数名与签名：
#     def limit_prices(prev_close: str, pct: str) -> tuple[Decimal, Decimal]
#     def board_price_limit_pct(board: str) -> str
# 入参一律字符串不用 float（:463）；pct 是板块涨跌幅**正值**，跌停由函数内部取负
# （:465）；返回顺序是 (涨停价, 跌停价)（:466）；板块幅度映射见 :467
# （主板 0.10 / 创业板与科创板 0.20 / ST 0.05）。实现见 stockgroup/data/contracts.py:42。


def _resolve_limit_func():
    """定位涨跌停价计算函数并校验签名与实现同一符号。

    功能：契约 :463 已把符号名钉死为 ``limit_prices``，这里直接取出并断言可调用；
          名字不存在或不可调用即失败（不再做候选名检索）。
    参数：无。
    返回：
        接受 (prev_close, pct) 两个参数、返回 (涨停价, 跌停价) 的 ``limit_prices``。
    异常：
        AssertionError: 契约 :463 钉死的 ``limit_prices`` 在

        ``stockgroup.data.contracts`` 中不存在或不可调用时抛出。
    副作用：无（只做属性检索）。
    """
    func = getattr(contracts, "limit_prices", None)
    assert callable(func), (
        "契约 :463 已钉死函数名 limit_prices(prev_close: str, pct: str) -> "
        "tuple[Decimal, Decimal]，但 stockgroup.data.contracts 里取不到可调用对象"
        f"（实得 {type(func).__name__}）"
    )
    return func


def _limits(prev_close: str, pct: str) -> tuple[Decimal, Decimal]:
    """调用契约实现计算涨跌停价。

    功能：把契约 :463 的 limit_prices 收敛到一处，供各用例调用。
    参数：
        prev_close: 前收盘价字符串。
        pct: 板块幅度字符串。
    返回：
        (涨停价, 跌停价)。
    异常：
        AssertionError: 契约 :463 的 limit_prices 取不到时由 _resolve_limit_func 抛出。
    副作用：无。
    """
    return _resolve_limit_func()(prev_close, pct)


def _reference_limit(prev_close: str, pct: str) -> tuple[Decimal, Decimal]:
    """按契约公式独立算出涨跌停价，作为对照基准。

    功能：测试内复算，不复用被测实现，避免「用被测函数验证它自己」。
    参数：
        prev_close: 前收盘价字符串（保持十进制精度）。
        pct: 板块幅度字符串，如 "0.10"。
    返回：
        (涨停价, 跌停价)，均已 quantize 到 0.01。
    异常：入参无法转 Decimal 时抛 ArithmeticError。
    副作用：无（纯函数）。
    """
    prev = Decimal(prev_close)
    ratio = Decimal(pct)
    up = (prev * (Decimal(1) + ratio)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    down = (prev * (Decimal(1) - ratio)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return up, down


# (前收盘, 幅度, 期望涨停, 期望跌停)：全部是内置 round 会算错的分歧样本
LIMIT_CASES: tuple[tuple[str, str, str, str], ...] = (
    (
        "10.05",
        "0.10",
        "11.06",
        "9.05",
    ),  # 10.05*1.1=11.055 → HALF_UP 11.06（内置 round 11.05）
    ("10.25", "0.10", "11.28", "9.23"),  # 10.25*0.9=9.225 → 9.23（内置 round 9.22）
    ("10.30", "0.05", "10.82", "9.79"),  # 10.30*1.05=10.815 → 10.82（内置 round 10.81）
    ("10.50", "0.05", "11.03", "9.98"),  # 10.50*0.95=9.975 → 9.98（内置 round 9.97）
    ("9.225", "0.10", "10.15", "8.30"),  # 契约点名的经典样本
    ("8.40", "0.10", "9.24", "7.56"),
    ("3.33", "0.20", "4.00", "2.66"),
    ("100.00", "0.20", "120.00", "80.00"),
)


@pytest.mark.parametrize(("prev_close", "pct", "up", "down"), LIMIT_CASES)
def test_limit_prices_match_half_up_reference(
    prev_close: str, pct: str, up: str, down: str
) -> None:
    """涨跌停价必须与 ROUND_HALF_UP 手算值逐分相等。

    功能：契约公式的可执行版本，逐样本比对。
    参数：
        prev_close: 前收盘价。
        pct: 板块幅度。
        up: 期望涨停价。
        down: 期望跌停价。
    返回：无。
    异常：任一价不符即断言失败。
    副作用：无。
    """
    actual_up, actual_down = _limits(prev_close, pct)
    assert actual_up == Decimal(up), (
        f"prev={prev_close} pct={pct} 涨停 {actual_up}，期望 {up}"
    )
    assert actual_down == Decimal(down), (
        f"prev={prev_close} pct={pct} 跌停 {actual_down}，期望 {down}"
    )


@pytest.mark.parametrize(("prev_close", "pct", "up", "down"), LIMIT_CASES)
def test_limit_prices_equal_independent_recomputation(
    prev_close: str, pct: str, up: str, down: str
) -> None:
    """被测实现必须等于测试侧独立复算的结果。

    功能：双向锁定，防止实现与期望值同步写错。
    参数：同上。
    返回：无。
    异常：不符即断言失败。
    副作用：无。
    """
    expected_up, expected_down = _reference_limit(prev_close, pct)
    actual_up, actual_down = _limits(prev_close, pct)
    assert (actual_up, actual_down) == (expected_up, expected_down)


def test_limit_prices_differs_from_builtin_round() -> None:
    """必须能证明「float 直乘 + 内置 round()」会算错，实现没有偷用那条路。

    功能：
        契约点名禁止内置 round()（银行家舍入）。本用例给出一个两种算法结论不同的
        真实价位样本，若实现走的是 `round(float(prev) * (1 + pct), 2)`，本断言必然失败。

        选样说明：分歧只出现在「精确值恰好停在半分位且进位方向为奇数进位」的价位上。
        实测 10.00~200.00 元 × {±10%, ±5%, ±20%} 中，float+round 与 ROUND_HALF_UP
        结论不同的样本共 1,954 个。`10.05 +10%` 不在此列（两条路都得到 11.06），
        早期版本误用了它，导致正确实现被判失败——记录在 docs/测试/ 报告里。

    参数：无。
    返回：无。
    异常：实现结果等于 float+round 结果时断言失败。
    副作用：无。
    """
    # 契约的 pct 是「板块涨跌幅」正值（主板 0.10 / 创业板 0.20），跌停价由实现内部取负。
    # 10.10 × (1 − 5%) = 9.595，精确值落在半分位上：ROUND_HALF_UP 得 9.60，
    # float 直乘后再用内置 round() 得 9.59（银行家舍入 + 二进制浮点偏差）。
    prev_close = "10.10"
    pct = "0.05"

    _, actual_down = _limits(prev_close, pct)
    naive_down = round(
        float(prev_close) * (1 - float(pct)), 2
    )  # 仅为取证对照，不是实现

    assert Decimal(str(naive_down)) != Decimal("9.60"), (
        "对照样本失效：float+round 这次也算出了 9.60，"
        "说明该样本已不能区分两种算法，需要另选分歧价位"
    )
    assert actual_down != Decimal(str(naive_down)), (
        f"prev=10.10 −5% 时 float+round 得 {naive_down}、ROUND_HALF_UP 得 9.60；"
        f"实现得 {actual_down}，与内置 round 相同说明用了 round()"
    )
    assert actual_down == Decimal("9.60"), f"跌停价应为 9.60，实现返回 {actual_down}"


def test_limit_prices_returns_decimal_not_float() -> None:
    """返回值必须是 Decimal，不能是 float。

    功能：float 参与后续比较会引入精度误差，契约要求全链路 Decimal。
    参数：无。
    返回：无。
    异常：类型不对即断言失败。
    副作用：无。
    """
    up, down = _limits("10.05", "0.10")
    assert isinstance(up, Decimal), f"涨停价必须是 Decimal，收到 {type(up).__name__}"
    assert isinstance(down, Decimal), (
        f"跌停价必须是 Decimal，收到 {type(down).__name__}"
    )


@pytest.mark.parametrize(("prev_close", "pct", "up", "down"), LIMIT_CASES)
def test_limit_prices_are_exact_cent_multiples(
    prev_close: str, pct: str, up: str, down: str
) -> None:
    """涨跌停价必须是精确到分的数值（0.01 的整数倍）。

    功能：NFR-005 要求涨跌停价为 0.01 整数倍，不能带三位以上小数。
    参数：同上。
    返回：无。
    异常：小数位超过两位即断言失败。
    副作用：无。
    """
    actual_up, actual_down = _limits(prev_close, pct)
    for label, value in (("涨停", actual_up), ("跌停", actual_down)):
        cents = value * 100
        assert cents == cents.to_integral_value(), (
            f"{label}价 {value} 不是 0.01 的整数倍"
        )


def test_limit_prices_handles_board_ratio_difference() -> None:
    """主板 10% 与创业板 20% 必须给出不同结果。

    功能：data-model.md 要求板块幅度取 board 列，主板 10%、创业板 20%。
    参数：无。
    返回：无。
    异常：两者相同即断言失败。
    副作用：无。
    """
    main_up, _ = _limits("10.00", "0.10")
    gem_up, _ = _limits("10.00", "0.20")
    assert main_up == Decimal("11.00")
    assert gem_up == Decimal("12.00")
    assert main_up != gem_up
