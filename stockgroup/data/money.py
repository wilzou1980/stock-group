"""金额换算模块：元/万元/亿元 ↔ 整数分的唯一换算层。

功能：
    只负责金额与整数分之间的换算，不做任何业务判定；不处理比率类字段（如 PE、PB、
    换手率），那些字段保留原始 REAL 精度，详见 data-model.md §5.1「精度分界」一节。
    全仓库禁止出现第二处 `int(x * 100)` 之类的换算，一律经本模块。

    三个入口对应 data-model.md §2.9.11 的三档源单位：
    ①`yuan_to_cents()` —— 元 ×100（财务报表、derived、working_capital、事件价）
    ②`wan_to_cents()` —— 万元 ×1e6（snapshot.amount、moneyflow 全列、lhb、block.amount）
    ③`yi_to_cents()` —— 亿元 ×1e10（snapshot 市值两列、indicators 全金额列）

为什么不能直接用 float 乘：
    `int(2.675 * 100)` 得 267 而非 268，`int(1.005 * 100)` 得 100 而非 101——
    IEEE 754 无法精确表示这些十进制小数。规范 3.2-11 因此要求金额一律走
    `Decimal` + `ROUND_HALF_UP`，并禁用内置 `round()`（内置是银行家舍入）。

参数：无。
返回：无。
异常：无（模块级只定义常量与函数）。
副作用：无。

依据：data-model.md §5.1 第 449~505 行、§2.9.11 单位换算表；规范 v1.1 §1.6 与 §3.2-11。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# 一元的分数表示；换算的乘数基准，写成具名常量，避免各处散落魔法数 100
CENTS_PER_YUAN: int = 100

# 分的整数表示，用于 quantize 的模板；写成常量避免每次构造 Decimal 字面量
_ONE_CENT: Decimal = Decimal(1)

# 元的两位小数表示，用于反向换算的 quantize 模板
_YUAN_TWO_DP: Decimal = Decimal("0.01")

# 一整分的表示，用于把放大后的金额量化成整数分
_ONE_CENT_UNIT: Decimal = Decimal(1)

# 一万元的分数表示：1 万元 = 10,000 元 = 1,000,000 分。
# 用于 snapshot.amount、moneyflow 的全部资金列、event_lhb 四列、event_block.amount
CENTS_PER_WAN: int = 1_000_000

# 一亿元的分数表示：1 亿元 = 100,000,000 元 = 10,000,000,000 分。
# 用于 snapshot.float_mv/total_mv 与 financial_indicator 的全部金额列
CENTS_PER_YI: int = 10_000_000_000


def yuan_to_cents(value: str | float | Decimal) -> int:
    """把元金额换算为整数分。

    功能：
        `Decimal(str(value)) * 100` 后按 `ROUND_HALF_UP` 取整。先 `str(value)`
        是为了让 float 入参走十进制字面量路径——直接 `Decimal(float)` 会把 float
        的二进制误差一并带进来，`2.675` 会变成 `2.67499999...` 从而舍成 267。
        超过两位小数时按 `ROUND_HALF_UP` 进位而不是报错，因为契约用例明确要求
        `3140.055 → 314006`（data-model.md §5.1 与 tests/unit/test_money.py）。

    参数：
        value: 元金额，可为 CSV 原始字符串、float 或 Decimal。

    返回：
        整数分；负数金额（如 `-20379.25`）返回负的整数分，符号保留。

    异常：
        ValueError: 当输入无法解析为十进制数时抛出（空串、`None`、`"abc"` 均属此类）。
        ArithmeticError: 当输入是 NaN / Infinity 等无法量化为有限整数时抛出。

    副作用：
        无（纯函数，不修改入参，不读写外部状态）。
    """
    try:
        amount = Decimal(str(value))
    except InvalidOperation as err:
        # 把 decimal 的 InvalidOperation 统一转成 ValueError：
        # 调用方关心的是「这个字段不是数字」，不该被迫理解 decimal 的异常体系。
        raise ValueError(f"金额无法解析为数字：{value!r}") from err
    if not amount.is_finite():
        raise ArithmeticError(f"金额必须是有限数，收到 {value!r}")
    return int((amount * CENTS_PER_YUAN).quantize(_ONE_CENT, rounding=ROUND_HALF_UP))


def cents_to_yuan(amount_cents: int) -> Decimal:
    """把整数分还原为元，供报告渲染使用。

    功能：
        除以 100 后量化到两位小数。量化模板固定为 `0.01`，因此返回值的小数位恒为
        两位，报告里可以直接字符串化，不需要再补零。

    参数：
        amount_cents: 整数分金额。

    返回：
        精确到两位小数的 Decimal 元金额；负数分返回负数元。

    异常：
        TypeError: 当入参不是 int 时抛出。float 会被静默取整丢掉小数位，
            `Decimal` 与字符串则会让后续比较出现类型不一致，三者都必须拒绝。

    副作用：
        无（纯函数）。
    """
    # 类型校验必须放在换算之前：`Decimal("205173")` 是合法运算，
    # 若先换算再校验，字符串入参会一路算下去，问题被推迟到更远的地方才暴露。
    if not isinstance(amount_cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(amount_cents).__name__}")
    return (Decimal(amount_cents) / CENTS_PER_YUAN).quantize(_YUAN_TWO_DP)


def _scaled_to_cents(value: str | float | Decimal, factor: int, unit_label: str) -> int:
    """把以某单位为计价的金额换算为整数分的内部实现。

    功能：
        `wan_to_cents()` 与 `yi_to_cents()` 的唯一实现，两者只有乘数不同。
        换算走 `Decimal(str(value))` 再乘 `factor`，最后按 `ROUND_HALF_UP`
        量化到整数分——与 `yuan_to_cents()` 同一条路径，避免出现两套舍入口径。

        为什么先把源值转成 `Decimal(str(value))`：`snapshot.amount` 这类源值
        带 1~2 位小数（如 `'12345.67'`），先转字符串再进 `Decimal` 才能保住
        十进制原值；直接 `Decimal(float)` 会把二进制误差一并带进来。

    参数：
        value: 以 `unit_label` 为单位的源金额，可为 CSV 原始字符串、float 或 Decimal。
        factor: 该单位的一单位等于多少分（万元 `1_000_000`、亿元 `10_000_000_000`）。
        unit_label: 单位中文名，仅用于拼接异常消息（如 `'万元'`）。

    返回：
        整数分；负值（资金净流出）返回负整数分，符号保留。

    异常：
        ValueError: 入参无法解析为十进制数时抛出（空串、`None`、`'abc'` 均属此类）。
        ArithmeticError: 入参是 NaN / Infinity 等无法量化为有限整数时抛出。

    副作用：无（纯函数）。
    """
    try:
        amount = Decimal(str(value))
    except InvalidOperation as err:
        raise ValueError(f"{unit_label}金额无法解析为数字：{value!r}") from err
    if not amount.is_finite():
        raise ArithmeticError(f"{unit_label}金额必须是有限数，收到 {value!r}")
    return int((amount * factor).quantize(_ONE_CENT_UNIT, rounding=ROUND_HALF_UP))


def wan_to_cents(value: str | float | Decimal) -> int:
    """把以万元为单位的金额换算为整数分。

    功能：
        1 万元 = 10,000 元 = 1,000,000 分，故乘 `CENTS_PER_WAN`。
        适用于 `snapshot.amount`、`moneyflow` 的全部资金列、`event_lhb` 的四个
        金额列、`event_block.amount`（依据 data-model.md §2.9.11 的单位表）。

    参数：
        value: 万元金额，可为 CSV 原始字符串、float 或 Decimal。

    返回：
        整数分；负的净流出返回负数。

    异常：
        ValueError: 入参无法解析为十进制数时抛出。
        ArithmeticError: 入参非有限数时抛出。

    副作用：无（纯函数）。
    """
    return _scaled_to_cents(value, CENTS_PER_WAN, "万元")


def yi_to_cents(value: str | float | Decimal) -> int:
    """把以亿元为单位的金额换算为整数分。

    功能：
        1 亿元 = 100,000,000 元 = 10,000,000,000 分，故乘 `CENTS_PER_YI`。
        适用于 `snapshot.float_mv` / `total_mv` 与 `financial_indicator` 的全部
        金额列（依据 data-model.md §2.9.11 的单位表）。实测最大 `total_mv`
        3.179e15 分，仍在 SQLite INT64 上限 9.223e18 之内。

    参数：
        value: 亿元金额，可为 CSV 原始字符串、float 或 Decimal。

    返回：
        整数分；负值返回负数。

    异常：
        ValueError: 入参无法解析为十进制数时抛出。
        ArithmeticError: 入参非有限数时抛出。

    副作用：无（纯函数）。
    """
    return _scaled_to_cents(value, CENTS_PER_YI, "亿元")
