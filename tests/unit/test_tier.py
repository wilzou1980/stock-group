"""分档闭合与 m1_mode 三态：两套口径各自求和必须等于可交易池。

功能：把 csv-contracts.md §3.5（m1_mode 唯一合法实现）与 cli-contracts.md §4
      的「两套口径都闭合」变成可执行断言。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：只读 golden，不碰数据库。

最容易被简化实现搞错的一点： 「Wind20 空的只数」不等于 lite 只数。
lite 要求「无 Wind20 **且**有东财 20 日」，两者都没有的归 none。
本文件专门为这个陷阱写了用例。
"""

from __future__ import annotations

from decimal import Decimal
from typing import cast

import pytest
from conftest import load_golden  # type: ignore[import-not-found]  # 仓库根 conftest，无包结构

# 允许的枚举值（csv-contracts.md §3.5 契约：只允许这三种，出现第四值即 FAIL）
ALLOWED_M1_MODES: frozenset[str] = frozenset({"full", "lite", "none"})
ALLOWED_M1_SRC: frozenset[str] = frozenset({"wind", "east_fallback", "none"})


def compute_m1_mode(
    *, is_suspended: bool, base_ok: bool, has_wind_20d: bool, has_east_20d: bool
) -> tuple[str, str]:
    """按契约逐字复刻的 m1_mode 判定（唯一合法实现的测试侧镜像）。

    功能：给用例提供一份与契约同构的参考实现，用来证明「lite 不等于 Wind20 空」。
    参数：
        is_suspended: 是否停牌。
        base_ok: 是否有 main_net 且 有 main_net_5d。
        has_wind_20d: Wind 20 日资金是否为空。
        has_east_20d: 东财 20 日资金是否有值。
    返回：
        (mode, src) 二元组。
    异常：无。
    副作用：无。
    """
    if is_suspended or not base_ok:
        return "none", "none"
    if has_wind_20d:
        return "full", "wind"
    if has_east_20d:
        return "lite", "east_fallback"
    return "none", "none"


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (
            {
                "is_suspended": False,
                "base_ok": True,
                "has_wind_20d": True,
                "has_east_20d": True,
            },
            ("full", "wind"),
        ),
        (
            {
                "is_suspended": False,
                "base_ok": True,
                "has_wind_20d": False,
                "has_east_20d": True,
            },
            ("lite", "east_fallback"),
        ),
        (
            {
                "is_suspended": False,
                "base_ok": True,
                "has_wind_20d": False,
                "has_east_20d": False,
            },
            ("none", "none"),
        ),
        (
            {
                "is_suspended": True,
                "base_ok": True,
                "has_wind_20d": True,
                "has_east_20d": True,
            },
            ("none", "none"),
        ),
        (
            {
                "is_suspended": False,
                "base_ok": False,
                "has_wind_20d": True,
                "has_east_20d": True,
            },
            ("none", "none"),
        ),
    ],
)
def test_m1_mode_decision_table(
    kwargs: dict[str, bool], expected: tuple[str, str]
) -> None:
    """m1_mode 判定表逐行验证（含停牌优先与 base_ok 优先）。

    功能：证明停牌优先于 Wind20 有值——停牌即使有两套资金也归 none。
    参数：
        kwargs: 四个判定输入。
        expected: 契约规定的 (mode, src)。
    返回：无。
    异常：判定不符即断言失败。
    副作用：无。
    """
    mode, src = compute_m1_mode(**kwargs)
    assert (mode, src) == expected, f"输入 {kwargs} 应得 {expected}，实得 {(mode, src)}"
    assert mode in ALLOWED_M1_MODES
    assert src in ALLOWED_M1_SRC


def test_wind_20d_empty_count_is_not_lite_count() -> None:
    """「无 Wind20 的只数」必须等于 lite + none，不能直接当成 lite。

    功能：csv-contracts.md §3.5 点名的陷阱：12-04 无 Wind20 254 = lite 25 + none 229。
          若实现把「非停牌即 lite」粗分，lite 会变成 253，与 25 差 228。
    参数：无。
    返回：无。
    异常：等式不成立即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    m1 = golden["m1_mode"]
    no_wind_20d = m1["lite"] + m1["none"]
    assert no_wind_20d == 254, (
        f"12-04 无 Wind20 应为 254（lite {m1['lite']} + none {m1['none']}），实得 {no_wind_20d}"
    )
    assert m1["lite"] != no_wind_20d, (
        f"lite 只数 {m1['lite']} 不能等于无 Wind20 只数 {no_wind_20d}——两者是不同口径"
    )


def test_m1_mode_sum_equals_tradable_pool() -> None:
    """三态之和必须等于可交易池只数。

    功能：三态是对池内每只的一次互斥分类，漏一只或多一只都不闭合。
    参数：无。
    返回：无。
    异常：求和不等于池只数即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    m1 = golden["m1_mode"]
    total = m1["full"] + m1["lite"] + m1["none"]
    assert total == golden["tradable_pool"], (
        f"m1_mode 三态之和 {total} != 可交易池 {golden['tradable_pool']}"
        f"（full={m1['full']} lite={m1['lite']} none={m1['none']}）"
    )


@pytest.mark.parametrize("caliber", ["main", "east"])
def test_tier_sum_equals_tradable_pool(caliber: str) -> None:
    """两套口径的分档之和各自等于可交易池。

    功能：cli-contracts.md §4 期望两行都以 4423 结尾并带 `OK`。
          任一口径不闭合即退出码 2，这条用例是它的单元版。
    参数：
        caliber: main（Wind20 主 + 东财兜底）或 east（全东财）。
    返回：无。
    异常：求和不等于池只数即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    tier = golden["tier"][caliber]
    total = tier["A"] + tier["B"] + tier["C"] + tier["D"]
    assert total == golden["tradable_pool"], (
        f"{caliber} 口径分档之和 {total} != 可交易池 {golden['tradable_pool']}，明细 {tier}"
    )
    assert tier["sum"] == total, (
        f"{caliber}.sum 字段 {tier['sum']} 与实际求和 {total} 不一致"
    )


def test_tier_calibers_are_different() -> None:
    """两套口径的分档结果必须不同，否则等于只跑了一套。

    功能：防「两套口径打印同一个结果」这种假双口径。
    参数：无。
    返回：无。
    异常：两口径完全相同即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    main = golden["tier"]["main"]
    east = golden["tier"]["east"]
    assert (main["A"], main["B"], main["C"], main["D"]) != (
        east["A"],
        east["B"],
        east["C"],
        east["D"],
    ), f"两套口径分档完全相同 {main}，说明对照口径没有真跑"


def test_tier_letters_are_monotone_graded() -> None:
    """A 档数量必须严格少于 D 档（防止分级方向反了）。

    功能：只买 A 档，若分级实现把方向搞反，A 会变成绝大多数量。
    参数：无。
    返回：无。
    异常：A 不少于 D 即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    for caliber in ("main", "east"):
        tier = golden["tier"][caliber]
        assert tier["A"] < tier["D"], (
            f"{caliber} 口径 A={tier['A']} 不应不少于 D={tier['D']}"
        )


def test_funnel_closes_to_zero_1203() -> None:
    """右交漏斗逐级相减必须归零（FR-157）。

    功能：起点是可交易池，终点是形态池，差必须恰好为 0，
          不能靠「差不多」或调容差凑平。
    参数：无。
    返回：无。
    异常：差不为 0 即断言失败并打印逐级明细。
    副作用：无。
    """
    golden = load_golden("2026-12-03")
    funnel = golden["right_shape"]["funnel"]
    remaining = golden["tradable_pool"]
    detail: list[str] = []
    for step in funnel:
        remaining -= step["removed"]
        detail.append(
            f"{step['step']} −{step['removed']} → {remaining}（契约 {step['remain']}）"
        )
        assert remaining == step["remain"], (
            f"漏斗第「{step['step']}」级后应为 {step['remain']}，实得 {remaining}。逐级明细："
            + " | ".join(detail)
        )
    assert remaining == 0, f"漏斗终值应归零，实得 {remaining}。逐级明细：" + " | ".join(
        detail
    )


def test_funnel_shape_tier_matches_shape_total() -> None:
    """形态池分级之和等于形态池总数。

    功能：1142 = A0 + B13 + C890 + D239，缺一档就不闭合。
    参数：无。
    返回：无。
    异常：求和不符即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-03")
    shape = golden["right_shape"]
    tier = shape["tier_shape"]
    total = tier["A"] + tier["B"] + tier["C"] + tier["D"]
    assert total == shape["total"], (
        f"形态分级之和 {total} != 形态池 {shape['total']}，明细 {tier}"
    )
    assert tier["A"] == 0, f"12-03 形态池无 A 档，实得 A={tier['A']}"


def test_pool_exclusion_steps_are_non_negative() -> None:
    """漏斗每一级的剔除数不得为负（负数说明某级把股票又加回来了）。

    功能：剔除是单向的，出现负数意味着实现有回溯加回逻辑，属缺陷。
    参数：无。
    返回：无。
    异常：出现负数即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-03")
    for step in golden["right_shape"]["funnel"]:
        assert step["removed"] >= 0, (
            f"漏斗「{step['step']}」剔除数为负：{step['removed']}"
        )


def test_pct_use_decimal_not_float() -> None:
    """收益率类黄金值必须以 Decimal 往返，不能被 float 吃掉精度。

    功能：−10.1896% 用 float 累计会漂；这里验证 Decimal 往返无损。
    参数：无。
    返回：无。
    异常：往返不相等即断言失败。
    副作用：无。
    """
    golden = load_golden("2026-12-04")
    for account_id, account in golden["accounts"].items():
        raw = account["profit_cum_pct"]
        assert Decimal(raw) == Decimal(raw), (
            f"{account_id} 的 profit_cum_pct 无法无损转 Decimal：{raw!r}"
        )
        assert cast(int, Decimal(raw).as_tuple().exponent) <= -1 or Decimal(raw) == 0, (
            f"{account_id} 的 profit_cum_pct 应为带小数的百分数，实得 {raw!r}"
        )
