"""日期归一化：紧凑格式与带横线格式必须等价。

功能：守住 cli-contracts.md §9 的硬契约——`20261204` 与 `2026-12-04` 归一到同一个
      date 对象，非法输入抛 UsageError。这条不守住，`check_daily.py` 那种
      「2026--1-2-02」路径拼错会造出 FAIL=4 假警报（真实发生过）。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（纯函数调用）。

依据：contracts/cli-contracts.md §9 第 331 行明确指出测试文件与断言写法。
"""

from __future__ import annotations

from datetime import date

import pytest

from stockgroup.cli import parse_date
from stockgroup.errors import UsageError

# 合法输入：两种写法必须归一到同一个 date
EQUIVALENT_PAIRS: tuple[tuple[str, str], ...] = (
    ("20261204", "2026-12-04"),
    ("20261203", "2026-12-03"),
    ("20261019", "2026-10-19"),
    ("20240417", "2024-04-17"),
    ("20231128", "2023-11-28"),
)

# 非法输入：格式错与日期不存在，两类都必须抛 UsageError
INVALID_INPUTS: tuple[str, ...] = (
    "2026-13-01",
    "202612",
    "",
    "2026/12/04",
    "26-12-04",
    "2026-02-30",
)


@pytest.mark.parametrize(("compact", "dashed"), EQUIVALENT_PAIRS)
def test_parse_date_accepts_both_formats(compact: str, dashed: str) -> None:
    """紧凑格式与带横线格式必须解析成同一个日期。

    功能：cli-contracts.md §9 的核心断言，两种写法等价。
    参数：
        compact: 紧凑日期串 YYYYMMDD。
        dashed: 带横线日期串 YYYY-MM-DD。
    返回：无。
    异常：解析结果不等即断言失败。
    副作用：无。
    """
    assert parse_date(compact) == parse_date(dashed), (
        f"{compact} 与 {dashed} 归一化结果不一致"
    )
    assert isinstance(parse_date(compact), date), (
        "parse_date 必须返回 datetime.date 对象"
    )


@pytest.mark.parametrize(("compact", "dashed"), EQUIVALENT_PAIRS)
def test_parse_date_normalizes_to_correct_calendar_day(
    compact: str, dashed: str
) -> None:
    """归一化结果必须是那个真实的日历日，不是别的日。

    功能：防止两种写法都错成同一个日期（等价但错）。
    参数：
        compact: 紧凑日期串。
        dashed: 带横线日期串。
    返回：无。
    异常：日期不符即断言失败。
    副作用：无。
    """
    expected = date(*(int(part) for part in dashed.split("-")))
    assert parse_date(compact) == expected
    assert parse_date(dashed) == expected


@pytest.mark.parametrize("bad", INVALID_INPUTS)
def test_parse_date_rejects_invalid_input_with_usage_error(bad: str) -> None:
    """非法日期必须抛 UsageError（退出码 1 的依据）。

    功能：契约要求非法输入走用法错误分支，不能静默返回 Today 也不能抛 ValueError。
    参数：
        bad: 非法日期串。
    返回：无。
    异常：未抛 UsageError 即断言失败。
    副作用：无。
    """
    with pytest.raises(UsageError):
        parse_date(bad)


def test_parse_date_does_not_return_today_on_bad_input() -> None:
    """非法输入不得回退成「今天」。

    功能：防止实现用 date.today() 兜底——那会让流水线静默跑错日期而门禁全绿。
    参数：无。
    返回：无。
    异常：未抛异常即断言失败。
    副作用：无。
    """
    with pytest.raises(UsageError):
        parse_date("2026-13-01")
    with pytest.raises(UsageError):
        parse_date("garbage")
