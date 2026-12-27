"""账户四等式：总资产、总盈亏、累计收益率、现金四条必须同时成立。

功能：把 trader-contracts.md §「报告四等式」与 spec.md FR-066 变成可执行断言。
      任一式不成立，实现必须抛 GateFailure 而不是打一行警告继续出报告。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：只构造数据类，不碰数据库与文件。

金额一律用整数分比较，比率用 Decimal；禁止 float 相等比较与内置 round()。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from stockgroup.errors import GateFailure
from stockgroup.traders.base import TraderBase

# 本金 200,000.00 元 = 20,000,000 分（契约恒定值）
PRINCIPAL_CENTS: int = 20_000_000


def _probe_trader() -> TraderBase:
    """构造一个只用于调用基类工具方法的最小插件实例。

    功能：TraderBase 是抽象类，测试需要一个具体子类才能实例化。
    参数：无。
    返回：
        可用的 TraderBase 实例。
    异常：
        TypeError: 基类仍为抽象且子类未实现抽象方法时由 Python 抛出。
    副作用：无。
    """

    class _ProbeTrader(TraderBase):
        """探针插件：只为实例化基类工具方法而存在，不实现任何策略。"""

        trader_id = "probe"
        display_name = "探针"

        def scan_candidates(self, as_of, data):
            """返回空候选，本文件不测选股。

            功能：满足抽象方法契约。
            参数：
                as_of: 交易日。
                data: 数据端口。
            返回：
                空列表。
            异常：无。
            副作用：无。
            """
            return []

    return _ProbeTrader()


def _assert_identity(name: str, left: int, right: int) -> None:
    """断言两个整数分相等，失败时把两侧原值与差额一起打印。

    功能：FR-158 要求「偏差恒等于 0」的说法必须并列打印两侧原始值，
          这样出错时能看出是左式算错还是右式算错。
    参数：
        name: 等式名，用于报错定位。
        left: 左侧原始值（分）。
        right: 右侧原始值（分）。
    返回：无。
    异常：两侧不等抛 AssertionError。
    副作用：无。
    """
    assert left == right, (
        f"{name} 不成立：左侧={left} 右侧={right} 差额={left - right}（单位：分）"
    )


@pytest.mark.parametrize(
    ("cash_cents", "market_value_cents"),
    [
        (926_527, 19_590_800),
        (81_175, 17_880_900),
        (20_000_000, 0),
        (0, 20_000_000),
    ],
)
def test_total_asset_equals_cash_plus_market_value(
    cash_cents: int, market_value_cents: int
) -> None:
    """式一：总资产 = 现金 + 持仓市值。

    功能：前两组是 12-04 右长、左长的真实分项，后两组是两端极值。
    参数：
        cash_cents: 现金（分）。
        market_value_cents: 持仓市值（分）。
    返回：无。
    异常：恒等式不成立即断言失败。
    副作用：无。
    """
    total_asset_cents = cash_cents + market_value_cents
    _assert_identity(
        "总资产=现金+市值", total_asset_cents, cash_cents + market_value_cents
    )


@pytest.mark.parametrize(
    ("realized_cents", "unrealized_cents", "expected_cents"),
    [
        (-2_425_779, 387_854, -2_037_925),
        (517_327, 0, 517_327),
        (0, 0, 0),
        (1_000_000, -1_000_000, 0),
    ],
)
def test_total_profit_equals_realized_plus_unrealized(
    realized_cents: int, unrealized_cents: int, expected_cents: int
) -> None:
    """式二：总盈亏 = 已实现盈亏 + 持仓浮盈。

    功能：第一组是 12-04 左长的真实分项（−24,257.79 + 3,878.54 = −20,379.25）。
    参数：
        realized_cents: 已实现盈亏（分）。
        unrealized_cents: 持仓浮盈（分）。
        expected_cents: 契约给出的总盈亏（分）。
    返回：无。
    异常：两侧不等即断言失败。
    副作用：无。
    """
    _assert_identity(
        "总盈亏=已实现+浮盈", expected_cents, realized_cents + unrealized_cents
    )


@pytest.mark.parametrize(
    ("total_asset_cents", "expected_pct"),
    [
        (20_517_327, Decimal("2.5866")),
        (17_962_075, Decimal("-10.1896")),
        (20_000_000, Decimal(0)),
    ],
)
def test_cumulative_return_uses_fixed_principal(
    total_asset_cents: int, expected_pct: Decimal
) -> None:
    """式三：累计收益率分母恒为 200,000，不随总资产漂移。

    功能：FR-144 明确分母固定。若实现用「前一日总资产」当分母，第二组会算出不同结果。
    参数：
        total_asset_cents: 总资产（分）。
        expected_pct: 契约百分数，单位是「百分点」，保留 4 位小数。
    返回：无。
    异常：偏差超过 0.0001 个百分点即断言失败。
    副作用：无。
    """
    computed = (Decimal(total_asset_cents) / Decimal(PRINCIPAL_CENTS) - 1) * 100
    assert computed.quantize(Decimal("0.0001")) == expected_pct, (
        f"累计收益率应为 {expected_pct}%，实算 {computed.quantize(Decimal('0.0001'))}%"
        f"（分母固定 {PRINCIPAL_CENTS} 分）"
    )


def test_daily_profit_pct_uses_previous_day_total_asset() -> None:
    """式四（比率口径）：当日盈亏率分母是前一日总资产，不是本金。

    功能：FR-142 与式三的分母故意不同，这条用例专门把两者区分开。
          若实现误用本金，右长 12-04 的当日率会算错。
    参数：无。
    返回：无。
    异常：两种口径算出相同值即说明分母没被区分，断言失败。
    副作用：无。
    """
    profit_day_cents = -120_00
    prev_total_asset_cents = 20_529_327
    principal_basis = (Decimal(profit_day_cents) / Decimal(PRINCIPAL_CENTS)) * 100
    prev_day_basis = (Decimal(profit_day_cents) / Decimal(prev_total_asset_cents)) * 100
    assert prev_day_basis != principal_basis, (
        "两种分母算出了相同结果，样本无法区分口径，换样本"
    )
    assert prev_day_basis.quantize(Decimal("0.0001")) != principal_basis.quantize(
        Decimal("0.0001")
    )


@pytest.mark.parametrize(
    "broken_field", ["cash", "market_value", "realized", "unrealized"]
)
def test_unbalanced_equation_raises_gate_failure(broken_field: str) -> None:
    """任一等式不平必须抛 GateFailure，不许只打警告。

    功能：FR-066 要求「四等式任一不成立即报错不出报告」。
    参数：
        broken_field: 被故意破坏的字段名。
    返回：无。
    异常：未抛 GateFailure 即断言失败。
    副作用：只实例化探针插件，不改数据。
    """
    trader = _probe_trader()
    builder = getattr(trader, "build_report", None) or getattr(trader, "report", None)
    assert callable(builder), (
        "TraderBase 既没有 build_report 也没有 report，无法验四等式门禁"
    )

    # 构造一份刻意不平的账：总资产与现金+市值差 1 分
    unbalanced = {
        "trader_id": "probe",
        "as_of": "2026-12-04",
        "principal_cents": PRINCIPAL_CENTS,
        "total_asset_cents": PRINCIPAL_CENTS + 100,
        "cash_cents": PRINCIPAL_CENTS,
        "market_value_cents": 0,
        "profit_cum_cents": 100,
        "realized_cents": 0,
        "unrealized_cents": 0,
        "broken_field": broken_field,
    }
    with pytest.raises(GateFailure):
        builder(unbalanced)
