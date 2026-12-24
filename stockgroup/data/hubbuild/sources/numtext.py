"""数值 → CSV 文本的规范化（派生层各源共用）。

功能：
    BOT 各脚本用 float + round 落盘，CSV 里是 `5.57`、`2.5`、`-7245.69` 这种
    去掉尾随零的形态。本项目禁 float，这里用 Decimal 复现同一文本：先量化到
    指定小数位，再 `normalize()` 去尾随零，最后用 `'f'` 格式避免出现 `1E+2`。
    这样跨日比对不会因为 `5.5700` 与 `5.57` 假报差异。

参数：见各函数。
返回：见各函数。
异常：无（非法输入一律返回空串，与「取不到就留空」的口径一致）。
副作用：无。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# 判为「空值」的文本形态（Wind 与东财都会回这些占位）
_BLANK_TEXTS: frozenset[str] = frozenset({"", "-", "--", "none", "null", "nan", "inf"})


def to_decimal(value: object) -> Decimal | None:
    """把任意原值转成 `Decimal`；无法解析或非有限值返回 None。

    功能：字符串先去空白并识别占位形态；`bool` 视为非法（避免 True → 1 的
        静默错误）；`NaN`/`inf` 一律 None。

    参数：
        value: 原值（str/int/float/Decimal/None）。

    返回：
        `Decimal` 或 None。

    异常：无。

    副作用：无。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        result = value
    else:
        text = str(value).strip()
        if text.lower() in _BLANK_TEXTS:
            return None
        try:
            result = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    return result if result.is_finite() else None


def decimal_text(value: object, places: int = 4) -> str:
    """量化到 `places` 位并去掉尾随零，返回与 BOT float 落盘同形的文本。

    功能：`5.5700` → `5.57`，`2.5` → `2.5`，`-0` → `0`；空值 → 空串。

    参数：
        value: 原值。
        places: 小数位数。

    返回：
        文本；无法解析时为空串。

    异常：无。

    副作用：无。
    """
    head = to_decimal(value)
    if head is None:
        return ""
    quantum = Decimal(1).scaleb(-places)
    text = format(head.quantize(quantum, rounding=ROUND_HALF_UP).normalize(), "f")
    return "0" if text == "-0" else text


def int_text(value: object) -> str:
    """整数列文本：能整除时去小数点，否则保留 `decimal_text` 形态。

    功能：Wind 的「天数」列有时回 `11`、有时回 `11.0`，统一成 `11`。

    参数：
        value: 原值。

    返回：
        文本；无法解析时为空串。

    异常：无。

    副作用：无。
    """
    head = to_decimal(value)
    if head is None:
        return ""
    if head == head.to_integral_value():
        return str(int(head))
    return decimal_text(head)
