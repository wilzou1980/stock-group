"""黄金值自洽校验：不依赖 stockgroup 实现，只校验黄金值文件自身是否数学闭合。

这些用例的作用是防止「黄金值抄错」——若 12-03/12-04 的钉死值之间四式不平、
分档合计不等于可交易池、漏斗不归零，那么后续所有回放用例的基准都是错的。

功能：对 tests/golden/*.json 做纯算术体检。
副作用：无（只读黄金值文件）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import load_golden  # type: ignore[import-not-found]  # 仓库根 conftest，无包结构

PRINCIPAL_CENTS = 20000000
ACCOUNT_IDS = ("rightlong", "leftlong", "right")


def _pct(numerator_cents: int, denominator_cents: int) -> Decimal:
    """计算收益率百分比，保留四位小数。

    功能：用 Decimal 计算 pct，禁止 float 相等比较。
    参数：
        numerator_cents: 分子金额（整数分）。
        denominator_cents: 分母金额（整数分）。
    返回：
        形如 Decimal('2.5866') 的百分比数值。
    异常：
        ZeroDivisionError: 分母为 0 时抛出。
    副作用：无（纯函数）。
    """
    if denominator_cents == 0:
        raise ZeroDivisionError("收益率分母不得为 0")
    ratio = Decimal(numerator_cents) / Decimal(denominator_cents) - Decimal(1)
    return (ratio * Decimal(100)).quantize(Decimal("0.0001"))


@pytest.mark.parametrize("as_of", ["2026-12-03", "2026-12-04"])
def test_golden_declares_as_of(as_of: str) -> None:
    """黄金值文件的 as_of 必须与请求日期一致。

    功能：防止 load_golden 读到邻近日期文件。
    参数：
        as_of: 交易日字符串。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden(as_of)
    assert data["as_of"] == as_of


@pytest.mark.parametrize("as_of", ["2026-12-03", "2026-12-04"])
def test_golden_principal_is_two_hundred_thousand(as_of: str) -> None:
    """每位交易员本金恒为 200,000.00 元（20,000,000 分）。

    功能：SC-001 的前提，本金口径不得随日期变。
    参数：
        as_of: 交易日字符串。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden(as_of)
    assert data["principal_cents"] == PRINCIPAL_CENTS


@pytest.mark.parametrize("as_of", ["2026-12-03", "2026-12-04"])
def test_golden_yuan_string_matches_cents(as_of: str) -> None:
    """黄金值里元字符串与整数分必须同源一致。

    功能：防止元/分两处各写一次导致不一致。
    参数：
        as_of: 交易日字符串。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden(as_of)
    for account_id in ACCOUNT_IDS:
        item = data["accounts"][account_id]
        expected = (Decimal(item["total_asset_cents"]) / Decimal(100)).quantize(
            Decimal("0.01")
        )
        assert Decimal(item["total_asset_yuan"]) == expected, (
            f"{as_of} {account_id} 元字符串 {item['total_asset_yuan']} 与整数分 "
            f"{item['total_asset_cents']} 换算不符"
        )


@pytest.mark.parametrize("as_of", ["2026-12-03", "2026-12-04"])
def test_golden_total_asset_equals_cash_plus_market_value(as_of: str) -> None:
    """四等式①：总资产 = 现金 + 持仓市值。

    功能：对每一位有现金/市值分项的交易员校验等式①。
    参数：
        as_of: 交易日字符串。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden(as_of)
    for account_id in ACCOUNT_IDS:
        item = data["accounts"][account_id]
        if "cash_cents" not in item:
            continue
        assert (
            item["total_asset_cents"] == item["cash_cents"] + item["market_value_cents"]
        ), (
            f"{as_of} {account_id} 等式①不成立：{item['total_asset_cents']} != "
            f"{item['cash_cents']} + {item['market_value_cents']}"
        )


def test_golden_1204_team_equals_sum_of_accounts() -> None:
    """团队合计必须等于三位交易员逐项相加。

    功能：校验团队总资产/现金/市值/盈亏四项与账户明细一致。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-04")
    accounts = data["accounts"]
    team = data["team"]
    assert team["total_asset_cents"] == sum(
        accounts[i]["total_asset_cents"] for i in ACCOUNT_IDS
    )
    assert team["cash_cents"] == sum(accounts[i]["cash_cents"] for i in ACCOUNT_IDS)
    assert team["market_value_cents"] == sum(
        accounts[i]["market_value_cents"] for i in ACCOUNT_IDS
    )
    assert team["profit_cum_cents"] == sum(
        accounts[i]["profit_cum_cents"] for i in ACCOUNT_IDS
    )


def test_golden_1204_profit_equals_realized_plus_unrealized() -> None:
    """四等式②：总盈亏 = 累计已实现 + 持仓浮盈亏。

    功能：左长两分项必须单独可加总，且等于其总盈亏。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-04")
    for account_id in ACCOUNT_IDS:
        item = data["accounts"][account_id]
        if item.get("realized_cents") is None or item.get("unrealized_cents") is None:
            continue
        assert (
            item["profit_cum_cents"]
            == item["realized_cents"] + item["unrealized_cents"]
        ), (
            f"{account_id} 等式②不成立：{item['profit_cum_cents']} != "
            f"{item['realized_cents']} + {item['unrealized_cents']}"
        )


def test_golden_1204_pct_uses_principal_and_prior_asset() -> None:
    """四等式③：累计收益率分母恒为 200000，团队为 600000。

    功能：逐账户重算 pct 并与黄金值四位小数比对。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-04")
    for account_id in ACCOUNT_IDS:
        item = data["accounts"][account_id]
        assert _pct(item["total_asset_cents"], PRINCIPAL_CENTS) == Decimal(
            item["profit_cum_pct"]
        ), f"{account_id} 累计收益率重算不符"
    team = data["team"]
    assert _pct(team["total_asset_cents"], team["principal_cents"]) == Decimal(
        team["profit_cum_pct"]
    )


def test_golden_tier_sum_equals_pool() -> None:
    """SC-006：分档合计 A+B+C+D 必须等于可交易池。

    功能：两套口径（主口径 + east）各自都要闭合。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    for as_of in ("2026-12-03", "2026-12-04"):
        data = load_golden(as_of)
        tier = data["tier"]
        assert tier["pool"] == data["tradable_pool"], (
            f"{as_of} 分档池与可交易池口径不一致"
        )
        for name in ("main", "east"):
            block = tier[name]
            total = block["A"] + block["B"] + block["C"] + block["D"]
            assert total == tier["pool"], (
                f"{as_of} {name} 口径合计 {total} != 池 {tier['pool']}"
            )
            assert block["sum"] == total, (
                f"{as_of} {name} 口径 sum 字段 {block['sum']} != {total}"
            )


def test_golden_1204_m1_mode_sum_equals_pool() -> None:
    """M1 三态只数合计必须等于可交易池。

    功能：full + lite + none == pool，三态互斥且完备。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-04")
    mode = data["m1_mode"]
    total = mode["full"] + mode["lite"] + mode["none"]
    assert total == mode["sum"], f"m1_mode 三项之和 {total} != sum 字段 {mode['sum']}"
    assert total == data["tradable_pool"], (
        f"m1_mode 三项之和 {total} != 池 {data['tradable_pool']}"
    )


def test_golden_1203_right_shape_funnel_closes_to_zero() -> None:
    """FR-157：漏斗逐级减法必须归零。

    功能：逐级校验 remain 递推与最终归零。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-03")
    shape = data["right_shape"]
    assert shape["funnel"][0]["remain"] == shape["pool"], (
        "漏斗起始 remain 必须等于可交易池"
    )
    previous = shape["funnel"][0]["remain"]
    for step in shape["funnel"][1:]:
        assert step["remain"] == previous - step["removed"], (
            f"漏斗 {step['step']} 不闭合：{previous} - {step['removed']} != {step['remain']}"
        )
        previous = step["remain"]
    assert previous == 0, f"漏斗最后一级 remain 必须为 0，实得 {previous}"


def test_golden_1203_funnel_labels_match_counters() -> None:
    """漏斗每一级的语义标签必须与策略 stat 计数器逐级对应，且顺序不得错位。

    功能：防止「数值对、语义错」——12-03 曾出现六行 step 标签整体错位
    （1484 被标成「日K不足130根」实为 loss_excluded 等），而只校验 remain
    递推的断言无法发现。本用例把 counter 名按 right.py 真实剔除顺序钉死。
    参数：无。
    返回：无。
    异常：标签错位、counter 名不在允许集合、顺序不符即抛 AssertionError。
    副作用：无。
    """
    # 顺序逐字对应 stockgroup/traders/right.py 的剔除顺序，此处独立抄写不引用生产常量
    expected = [
        ("可交易池", "-"),
        ("亏损股剔除", "loss_excluded"),
        ("财务字段缺失剔除", "np_missing"),
        ("无K线数据", "no_data"),
        ("日K不足135根", "too_short"),
        ("距52周低点过远", "pool_out"),
        ("无筑底形态", "no_shape"),
        ("形态池", "graded"),
    ]
    data = load_golden("2026-12-03")
    actual = [
        (step["step"], step.get("counter")) for step in data["right_shape"]["funnel"]
    ]
    assert actual == expected, f"漏斗标签/顺序错位。实得 {actual}，期望 {expected}"


def test_golden_1203_right_shape_tier_matches_total() -> None:
    """形态池分级合计必须等于形态池只数。

    功能：A0 + B13 + C890 + D239 == 1142。
    参数：无。
    返回：无。
    异常：断言失败即抛 AssertionError。
    副作用：无。
    """
    data = load_golden("2026-12-03")
    shape = data["right_shape"]
    grades = shape["tier_shape"]
    total = grades["A"] + grades["B"] + grades["C"] + grades["D"]
    assert total == shape["total"], f"形态分级合计 {total} != 形态池 {shape['total']}"
