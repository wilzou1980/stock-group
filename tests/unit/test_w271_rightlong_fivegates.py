"""W271 右长五关过滤验收（契约 D-4~D-7）。

功能：
    用契约 §1.4 的 12-11 典型样本逐只验证五关②③④⑤的判定与量纲：
    D-4 量纲与分布（②百分点 / ③量能 / ④突破价 / ⑤测度比各取典型样本）；
    D-5 ② 量纲（002563 恰等 -2.0 不含 ②、601766 -2.0144 不含 ②）；
    D-6 ④ 相对突破价（601886 已新高 +7.10% 含 ④、002946 +4.11% 不含 ④）；
    D-7 豁免（三只已新高者不含 ②⑤、但均含 ③）。
    期望卡点均为异源字面量（人工按契约表写死），不取生产常量、不取实现返回值。

参数：无。
返回：无。
异常：无。
副作用：无（纯函数判定，不写库、不写 data/outputs）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from stockgroup.traders.rightlong import _five_gates_hits

# 样本参数：代码 / 收盘分 / 52周高分 / 突破价分 / 止损分 / 量比 / 期望卡点（§1.4 反推）
# 反推法：dist%→hi=last/(1+dist%/100)；above5%→brk=last/(1+above5%/100)；
#         meas→risk=room/meas→stop=last-risk*last。全部人工核对到契约表卡点一致。
SAMPLES: tuple[tuple[str, int, int, int, int, Decimal, tuple[str, ...]], ...] = (
    # 老百姓：距高 -1.37%、量比 3.31（③过）、距突破 +7.41%、测度比 0.21 → ②④⑤
    ("603883", 1652, 1675, 1538, 1542, Decimal("3.31"), ("②", "④", "⑤")),
    # 中国中车：距高 -2.0144%（> -2.0 为假，不卡 ②）、量比 0.96、测度比 0.47 → ③⑤
    ("601766", 681, 695, 678, 651, Decimal("0.96"), ("③", "⑤")),
    # 江河集团：已新高（②⑤ 豁免）、量比 0.98（③卡）、距突破 +7.10%（④卡）→ ③④
    ("601886", 1494, 1494, 1395, 1400, Decimal("0.98"), ("③", "④")),
    # 森马服饰：距高恰 -2.00%（不卡 ②）、量比 1.16、测度比 0.34 → ③⑤
    ("002563", 637, 650, 632, 599, Decimal("1.16"), ("③", "⑤")),
    # 新乳业：距高 -2.83%、量比 2.11（③过）、距突破 +4.11%（④过）、测度比 0.40 → ⑤
    ("002946", 1926, 1982, 1850, 1786, Decimal("2.11"), ("⑤",)),
    # 浙江鼎力：已新高（②⑤ 豁免）、量比 0.92（③卡）、距突破 +3.10%（④过）→ ③
    ("603338", 6462, 6462, 6268, 6200, Decimal("0.92"), ("③",)),
    # 苏泊尔：已新高（②⑤ 豁免）、量比 0.90（③卡）、距突破 +8.92%（④卡）→ ③④
    ("002032", 5607, 5607, 5148, 5300, Decimal("0.90"), ("③", "④")),
)


def _sample(code: str) -> tuple[int, int, int, int, Decimal, tuple[str, ...]]:
    """按代码取一组样本参数（供参数化用例复用）。

    功能：从 SAMPLES 里找出指定代码的样本，返回除代码外的六项（末项为期望卡点）。

    参数：
        code: 6 位股票代码。

    返回：样本六元组 (收盘分, 高分, 突破分, 止损分, 量比, 期望卡点)。

    异常：代码不在 SAMPLES 时抛出 AssertionError（用例造数错误，早失败）。

    副作用：无。
    """
    for item in SAMPLES:
        if item[0] == code:
            return item[1:]
    raise AssertionError(f"样本 {code} 不在 SAMPLES 中")


@pytest.mark.parametrize("code", [item[0] for item in SAMPLES])
def test_five_gates_sample_hits_match_contract(code: str) -> None:
    """D-4：每个典型样本的卡点与契约 §1.4 逐字一致。

    功能：把 §1.4 反推的 7 个样本喂给 `_five_gates_hits`，断言命中关卡元组与
    人工写死的期望卡点逐项相等；覆盖 ②/③/④/⑤ 各关的典型命中与不命中。

    参数：
        code: 参数化的股票代码。

    返回：无。

    异常：无（断言失败即用例失败）。

    副作用：无。
    """
    last, hi, brk, stop, volr, expected = _sample(code)
    assert _five_gates_hits(last, hi, brk, stop, volr) == expected


def test_gate2_uses_percentage_points_not_fraction() -> None:
    """D-5：② 用百分点而非小数，002563 恰等 -2.0 不命中、601766 -2.0144 不命中。

    功能：
        002563 距高恰 -2.0000 个百分点（判定 `> -2.0` 为假）→ 卡点不含 ②；
        601766 距高 -2.0144 个百分点（同样 `> -2.0` 为假）→ 卡点不含 ②。
        若实现误按小数比（`-0.02 > -2.0` 恒真），两者会被误判命中 ②，本用例即红。

    参数：无。

    返回：无。

    异常：无。

    副作用：无。
    """
    last_002563, hi_002563, brk_002563, stop_002563, volr_002563, _ = _sample("002563")
    last_601766, hi_601766, brk_601766, stop_601766, volr_601766, _ = _sample("601766")
    assert "②" not in _five_gates_hits(
        last_002563, hi_002563, brk_002563, stop_002563, volr_002563
    )
    assert "②" not in _five_gates_hits(
        last_601766, hi_601766, brk_601766, stop_601766, volr_601766
    )
    # 反向对照：把 002563 收盘抬到 638（距高 -1.85 个百分点，> -2.0）→ ② 必须命中，证明判定承重
    assert "②" in _five_gates_hits(638, hi_002563, brk_002563, stop_002563, volr_002563)


def test_gate4_uses_breakout_price_not_ma5() -> None:
    """D-6：④ 距突破价而非 MA5；601886 已新高 +7.10% 含 ④、002946 +4.11% 不含 ④。

    功能：
        601886 相对突破价 +7.10%（> 5.0）→ 含 ④；002946 相对突破价 +4.11%（< 5.0）→ 不含 ④。
        若实现误用 MA5 口径或把已新高者的 ④ 也豁免，判定会翻面，本用例即红。

    参数：无。

    返回：无。

    异常：无。

    副作用：无。
    """
    last_601886, hi_601886, brk_601886, stop_601886, volr_601886, _ = _sample("601886")
    last_002946, hi_002946, brk_002946, stop_002946, volr_002946, _ = _sample("002946")
    assert "④" in _five_gates_hits(
        last_601886, hi_601886, brk_601886, stop_601886, volr_601886
    )
    assert "④" not in _five_gates_hits(
        last_002946, hi_002946, brk_002946, stop_002946, volr_002946
    )


def test_newhigh_exempts_gates2_and5_but_not_gates134() -> None:
    """D-7：三只已新高者不含 ②⑤、但均含 ③（volr 0.98/0.92/0.90 < 1.3）。

    功能：
        对 601886 / 603338 / 002032 三只已新高样本，断言 ②⑤ 均豁免（不命中）、
        ③ 均命中（量比不足 1.3）；证明「②⑤ 豁免、①③④ 不豁免」的错位规则正确。

    参数：无。

    返回：无。

    异常：无。

    副作用：无。
    """
    for code in ("601886", "603338", "002032"):
        last, hi, brk, stop, volr, _ = _sample(code)
        # 已新高前提自证：收盘价 >= 52 周高点
        assert last >= hi
        hits = _five_gates_hits(last, hi, brk, stop, volr)
        assert "②" not in hits, f"{code} 已新高不应命中 ②"
        assert "⑤" not in hits, f"{code} 已新高不应命中 ⑤"
        assert "③" in hits, f"{code} 量比 {volr} < 1.3 应命中 ③"
