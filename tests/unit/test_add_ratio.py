"""Q-35 分批比例用例：首批 40%、其后每批 ≤ 前批 80%、右长右交不受影响。

功能：
    钉住 `docs/决策/拍板记录_20261207_Q35.md` 的结论表：首批 = 该标的预算的 40%；
    其后每批 ≤ min(上一批实际成交金额 × 80%, 预算 ÷ 3)；40% 只作用于左长的
    分批建仓（备选路径），右长 / 右交首仓仍是一次到位。

    本文件**新建**、不改 `tests/unit/test_add_position.py`（那份由开发经理创建，
    团队协作规范 C-01）。两者边界：test_add_position.py 测五条件与两条禁止项，
    本文件只测 Q-35 的三个比例参数与账户分流。

参数：无。
返回：无。
异常：无（全部为 pytest 断言）。
副作用：无（全部纯计算或 :memory:）。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from stockgroup import config
from stockgroup.traders import addposition
from stockgroup.traders.buy import plan_buy
from stockgroup.traders.leftlong import LeftLongTrader
from stockgroup.traders.right import RightTrader
from stockgroup.traders.rightlong import RightLongTrader

# 用例统一的总资产：20 万元 = 20,000,000 分（与决策文件 §二 的算例同基数）
TOTAL_ASSET_CENTS: int = 20_000_000

# 单只预算（分）。实测来源 `addposition._budget_cents(20_000_000)`：
# `position_limit(200000 元)` 先把 200000/3 量化到分得 66666.67 元，再 ×100 得 6,666,667 分。
# ⚠️ 决策文件与派工单都写作 6,666,666 分（它们从 66,666.66 元起算，少了 1 分）。
# 本用例按**程序实际值** 6,666,667 断言——断言必须钉住真实行为，
# 差一分的差额已在 W54 回执「与派工数字的差异」一节逐项列出。
BUDGET_CENTS: int = 6_666_667

# 首批上限（分）= 预算 × 40%，四舍五入到分 → 2,666,667
FIRST_BATCH_CAP_CENTS: int = 2_666_667

# 第 2 批上限（分）= min(首批实际含费 2,666,667 × 80% = 2,133,334, 预算 ÷ 3 = 2,222,222)
SECOND_BATCH_CAP_CENTS: int = 2_133_334

# 第 3 批上限（分）= min(2,133,334 × 80% = 1,706,667, 2,222,222)
THIRD_BATCH_CAP_CENTS: int = 1_706_667

# 用于 `plan_buy` 的计划成交价：1.00 元/股 = 100 分/股
PRICE_CENTS: int = 100


class _Candidate:
    """最小的候选股替身（`plan_buy` 只用 code 与 name 两个字段）。

    功能：避免为了测比例而构造完整的 `Candidate` 数据类。
    参数：见 `__init__`。
    返回：无。
    异常：无。
    副作用：无。
    """

    def __init__(self, code: str = "601398", name: str = "工商银行") -> None:
        """保存代码与简称。

        功能：记录两个字段。
        参数：
            code: 6 位股票代码。
            name: 股票简称。
        返回：无。
        异常：无。
        副作用：无。
        """
        self.code = code
        self.name = name


def _first_batch_qty(trader: Any) -> int:
    """用给定交易员跑一次首仓，返回计划股数。

    功能：
        构造「没持仓、现金充足」的最简输入调 `plan_buy`，只取股数，
        以此判断该账户的首仓金额上限是「总资产 1/3」还是「1/3 的 40%」。

    参数：
        trader: 交易员实例（提供 `trader_id` 与 `compute_fees`）。

    返回：计划买入股数（股）；不可买时为 0。

    异常：无。

    副作用：无（纯计算，不读写数据库）。
    """
    plan = plan_buy(
        trader=trader,
        candidate=_Candidate(),
        as_of=date(2026, 12, 8),
        price_cents=PRICE_CENTS,
        cash_cents=TOTAL_ASSET_CENTS,
        total_asset_cents=TOTAL_ASSET_CENTS,
        held_codes=[],
    )
    if plan is None:
        return 0
    return int(plan["qty"])


def test_budget_matches_program_actual_value() -> None:
    """单只预算必须先钉住程序实际值，后面三条比例断言都以它为基数。

    功能：
        走 `addposition._budget_cents`（唯一实现是 `position_limit`）算 20 万元
        总资产的单只预算，断言等于 6,666,667 分。这条若变，说明
        `config.POSITION_SIZE_DIVISOR` 或量化口径被动过，其余断言的前提全部失效。

    参数：无。
    返回：无。
    异常：不等于 6,666,667 分即断言失败。
    副作用：无。
    """
    actual = addposition._budget_cents(TOTAL_ASSET_CENTS)
    assert actual == BUDGET_CENTS, (
        f"总资产 20 万元的单只预算应为 {BUDGET_CENTS} 分（66,666.67 元），实得 {actual} 分"
    )


def test_first_batch_ratio_is_forty_percent_of_budget() -> None:
    """首批上限 = 该标的预算 × 40%（Q-35 拍板结论表第一行）。

    功能：
        直接调 `addposition.first_batch_budget_cents`，断言 6,666,667 分的 40%
        量化为 2,666,667 分；并断言常量本身是 0.40，防止有人改成 1/3 把拍板值抹掉。

    参数：无。
    返回：无。
    异常：比例或结果不符即断言失败。
    副作用：无。
    """
    assert config.ADD_POSITION_FIRST_RATIO == Decimal("0.40"), (
        f"首批比例必须是 Q-35 拍板的 0.40，实得 {config.ADD_POSITION_FIRST_RATIO}"
    )
    actual = addposition.first_batch_budget_cents(BUDGET_CENTS)
    assert actual == FIRST_BATCH_CAP_CENTS, (
        f"预算 {BUDGET_CENTS} 分的首批上限应为 {FIRST_BATCH_CAP_CENTS} 分，实得 {actual} 分"
    )
    # 首批必须**大于**条件④的 1/3 上限，否则说明 40% 被 1/3 压回去了（等于白拍）
    assert actual > BUDGET_CENTS // config.ADD_POSITION_BATCH_DIVISOR, (
        "首批 40% 必须大于「预算 ÷ 3」的旧口径，实得首批反而更小"
    )


def test_first_batch_ratio_rejects_non_positive_budget() -> None:
    """预算非正时首批比例必须抛 ValueError，不许静默返回 0 或负数。

    功能：0 分的 40% 无意义，静默返回 0 会让调用方以为「可买但额度为零」，掩盖上游错误。

    参数：无。
    返回：无。
    异常：未抛 ValueError 即断言失败。
    副作用：无。
    """
    try:
        addposition.first_batch_budget_cents(0)
    except ValueError:
        return
    raise AssertionError("预算为 0 时 first_batch_budget_cents 必须抛 ValueError")


def test_second_batch_cap_uses_decay_not_divisor() -> None:
    """第 2 批上限 = min(首批实际含费 × 80%, 预算 ÷ 3) = 2,133,334 分（递减值更紧）。

    功能：
        以首批实际含费 2,666,667 分为「上一批金额」，断言第 2 批上限取递减值
        2,133,334 而不是 1/3 的 2,222,222——这条证明「≤80% 递减」真的在生效，
        不是把 1/3 换个名字继续用。

    参数：无。
    返回：无。
    异常：结果不是 2,133,334 即断言失败。
    副作用：无。
    """
    assert config.ADD_POSITION_DECAY_RATIO == Decimal("0.80"), (
        f"递减比例必须是 Q-35 拍板的 0.80，实得 {config.ADD_POSITION_DECAY_RATIO}"
    )
    actual = addposition.per_batch_cap_cents(BUDGET_CENTS, FIRST_BATCH_CAP_CENTS)
    assert actual == SECOND_BATCH_CAP_CENTS, (
        f"第 2 批上限应为 {SECOND_BATCH_CAP_CENTS} 分，实得 {actual} 分"
    )
    divisor_cap = BUDGET_CENTS // config.ADD_POSITION_BATCH_DIVISOR
    assert actual < divisor_cap, (
        f"第 2 批必须由 80% 递减主导（{actual} 分应小于 1/3 上限 {divisor_cap} 分）"
    )


def test_third_batch_cap_keeps_decaying() -> None:
    """第 3 批上限 = min(第 2 批 × 80%, 预算 ÷ 3) = 1,706,667 分。

    功能：
        连做两轮递减，证明每批都在上一批**实际金额**上乘 0.8（不是恒按预算算），
        且第 3 批仍小于 1/3 上限，验证决策文件 §3.2「条件④永不触发」的判断。

    参数：无。
    返回：无。
    异常：结果不是 1,706,667 即断言失败。
    副作用：无。
    """
    actual = addposition.per_batch_cap_cents(BUDGET_CENTS, SECOND_BATCH_CAP_CENTS)
    assert actual == THIRD_BATCH_CAP_CENTS, (
        f"第 3 批上限应为 {THIRD_BATCH_CAP_CENTS} 分，实得 {actual} 分"
    )


def test_per_batch_cap_rejects_non_positive_last_batch() -> None:
    """上一批金额非正时 per_batch_cap_cents 必须抛 ValueError。

    功能：
        拿 0 或负数当「上一批实际成交金额」既算不出递减也没有意义，
        静默返回 0 会被上层当成「本批额度为零」而掩盖数据错误。

    参数：无。
    返回：无。
    异常：未抛 ValueError 即断言失败。
    副作用：无。
    """
    for bad_value in (0, -1):
        try:
            addposition.per_batch_cap_cents(BUDGET_CENTS, bad_value)
        except ValueError:
            continue
        raise AssertionError(
            f"上一批金额为 {bad_value} 分时 per_batch_cap_cents 必须抛 ValueError"
        )


def test_left_long_first_batch_is_forty_percent_sixy_six_hands() -> None:
    """左长首仓按 40% 预算买：1.00 元/股时只买 266 手（26,600 股）。

    功能：
        走 `buy.plan_buy` 的真实首仓分支（不是单独调比例函数），
        证明 40% 确实接进了买入路径。预期股数 = 2,666,667 分 ÷ (100 分 × 100 股)
        向下取整 = 266 手 = 26,600 股；若仍是旧的 1/3 口径会买成 666 手。

    参数：无。
    返回：无。
    异常：股数不是 26,600 即断言失败。
    副作用：无。
    """
    qty = _first_batch_qty(LeftLongTrader())
    assert qty == 26_600, (
        f"左长首仓应先按 40% 预算（2,666,667 分）取整手，1.00 元/股应买 26,600 股，实得 {qty} 股"
    )


def test_right_long_and_right_first_batch_unchanged() -> None:
    """右长与右交首仓**不受 40% 影响**，仍是总资产 1/3 一次到位（66,600 股）。

    功能：
        Q-35 决策文件 §三点五明确「40% 只约束左长分批建仓（备选路径）」，
        右长/右交的手册没有分批概念（右交写「建仓为一次性全仓」）。
        同样的总资产与价格下，两者必须买 666 手 = 66,600 股，
        **与左长的 266 手形成对照**——这条是本轮最容易误伤的地方。

    参数：无。
    返回：无。
    异常：任一账户股数不是 66,600 即断言失败。
    副作用：无。
    """
    for trader in (RightLongTrader(), RightTrader()):
        qty = _first_batch_qty(trader)
        assert qty == 66_600, (
            f"{trader.trader_id} 首仓不受 Q-35 的 40% 约束，应买 66,600 股，实得 {qty} 股"
        )


def test_left_long_first_batch_not_exceed_cash() -> None:
    """40% 与现金取小：现金只有 1 万元时按现金买，不许因 40% 而超支。

    功能：
        40% 是**金额上限**不是定额。现金 1,000,000 分（1 万元）时，
        1.00 元/股只买 100 手 = 10,000 股，而不是 26,600 股。

        断言钉的是**成交额**不超现金（10,000 × 100 分 = 1,000,000 分），
        不是「含费成本」不超现金：首仓路径沿用 `buy()` 既有口径——按成交额
        取整手、佣金另计，因此含费成本会是 1,000,300 分（佣金 0.03% = 300 分），
        比现金多 300 分。这条口径由 W43 的 `plan_buy` 与 `base.py` 原版 `buy()`
        共同决定，不是本轮引入；若将来要改成「按含费预算留佣金余量」，
        应先报缺口再动，不在本用例里偷偷放宽或收紧。

    参数：无。
    返回：无。
    异常：股数不对或成交额超出现金即断言失败。
    副作用：无。
    """
    cash_cents = 1_000_000
    plan = plan_buy(
        trader=LeftLongTrader(),
        candidate=_Candidate(),
        as_of=date(2026, 12, 8),
        price_cents=PRICE_CENTS,
        cash_cents=cash_cents,
        total_asset_cents=TOTAL_ASSET_CENTS,
        held_codes=[],
    )
    assert plan is not None, "现金 1 万元、股价 1 元时应能买至少一手，实得 None"
    assert int(plan["qty"]) == 10_000, (
        f"现金 1 万元时只能买 10,000 股，实得 {plan['qty']} 股"
    )
    amount_cents = int(plan["qty"]) * PRICE_CENTS
    assert amount_cents <= cash_cents, (
        f"成交额 {amount_cents} 分不得超出现金 {cash_cents} 分"
    )
