"""报告文本渲染的共用函数：元、比率、单价三种数字的显示形态。

功能：
    三个渲染出口（`brief` / `wechat` / `mail`）要写同一种金额、同一种比率、同一种
    单价。这个文件是它们的唯一来源——同一个数在简报里写 `205,173.27`、在微信里写
    `205173.27`，就是两份账，用户对不上。

    之所以不叫 `model_text.py`：它服务的是渲染层而不是 model 层，挂在 model 名下会
    让人以为只被 model 层调用（开发经理 2026-12-12 在契约 §8.1 里定的名）。

    三条显示口径（照 410 行既有简报逐字对齐）：
    ①**金额**：元、两位小数、千分位、负号用 U+2212；
    ②**比率**：百分点、4 位小数，盈亏类补正号，仓位类不补；
    ③**单价**：成本价与触发价 4 位小数，收盘价 2 位，无值写 `—` 不写 0。

参数：无（模块级只定义纯函数）。
返回：无（无模块级状态）。
异常：无（全部输入都是已经校验过的整数分与 `Decimal`）。
副作用：无（本模块不读写任何外部资源，也不改入参）。

依据：`contracts/csv-contracts.md:186-193`（产物结构）、
      `cli-contracts.md` 命令 8 期望输出、既有 `复盘简报_20261204.md` 实测 410 行。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from stockgroup.account import ledger
from stockgroup.report.model import RATIO_STEP

# 负号用 U+2212（减号）而不是 U+002D（连字符）：等宽字体里后者窄一截，混排看不出对齐。
# 单列成常量是为了让三个函数共用同一个字符，避免某人顺手打了一个普通连字符
MINUS_SIGN: str = "\u2212"

# 无值占位符：成本价/触发价取不到时写它，**不写 0.00**（0 是真实价格）
EMPTY_PLACEHOLDER: str = "\u2014"


def yuan_text(cents: int, signed: bool = False) -> str:
    """把整数分渲染成带千分位的元文本。

    功能：报告里的金额一律「元、两位小数、千分位、负号用 U+2212」呈现，
        与既有 410 行简报的写法一致（`205,173.27` / `−20,379.25`）。
        换算只经 `ledger.cents_to_yuan`，不在这里另写除法（规范 3.2-11 禁 float、
        禁内置 `round()`，而 `ledger` 用的是 `Decimal` + `ROUND_HALF_UP`）。

    参数：
        cents: 金额（分），可为负。
        signed: 是否强制带正负号（正数显示 `+`）；默认不加。

    返回：如 `205,173.27` / `−20,379.25` / `+5,173.27`。

    异常：无。
    副作用：无。
    """
    amount = ledger.cents_to_yuan(int(cents))
    text = f"{abs(amount):,.2f}"
    if amount < 0:
        return MINUS_SIGN + text
    if signed:
        return "+" + text
    return text


def ratio_text(value: Decimal, with_sign_digit: bool = True) -> str:
    """把百分点比率渲染成 4 位小数文本。

    功能：统一 4 位小数（与 `trader_view.percent_text` 同口径），负号同样用 U+2212。
        `with_sign_digit=False` 时不给正数补 `+`（用于「仓位 95.4842%」这类非盈亏比率）。

    参数：
        value: 百分点数值。
        with_sign_digit: 是否给正数补 `+`。

    返回：如 `+2.5866` / `−10.1896` / `0.0000` / `95.4842`。

    异常：无。
    副作用：无。
    """
    quantized = value.quantize(RATIO_STEP, rounding=ROUND_HALF_UP)
    if quantized < 0:
        return MINUS_SIGN + f"{abs(quantized):.4f}"
    if with_sign_digit and quantized > 0:
        return "+" + f"{quantized:.4f}"
    return f"{quantized:.4f}"


def price_text(cents: int | None) -> str:
    """把单价（分/股）渲染成 4 位小数文本。

    功能：成本价与触发价保留 4 位小数（样本里 `102.0306` / `8.4314`）。
        `None` 表示「无该价」，渲染成 `—` 而不是 0.00。

    参数：
        cents: 单价（分）；`None` 表示无值。

    返回：如 `102.0306`；无值为 `—`。

    异常：无。
    副作用：无。
    """
    if cents is None:
        return EMPTY_PLACEHOLDER
    return f"{Decimal(int(cents)) / Decimal(100):.4f}"


def close_price_text(cents: int | None) -> str:
    """把收盘价（分/股）渲染成 2 位小数文本。

    功能：收盘价与成本价位数不同（`103.51` vs `102.0306`），这个差异是既有简报的
        实际写法，不是笔误。混用会让持仓表两列对不齐。`None` 同样写 `—`。

    参数：
        cents: 收盘价（分）；`None` 表示当日无收盘价（停牌等）。

    返回：如 `103.51`；无值为 `—`。

    异常：无。
    副作用：无。
    """
    if cents is None:
        return EMPTY_PLACEHOLDER
    return f"{Decimal(int(cents)) / Decimal(100):.2f}"
