"""D-01-EXT 字段注释检查器的反向样本：故意混入缺注释与英文注释的字段。

功能：作为 `tools/check_field_comments.py` 的"必须判失败"输入。三个缺口各代表一类：
      `qty` 完全没有注释；`cost_cents` 只有英文注释（违反 R-03，检查器须按缺注释计）；
      `name` 只有英文注释且带默认值。`code` 是正确的对照组，不许被误报。
      本文件不是测试文件（文件名不以 test_ 开头），pytest 不会收集它。
参数：无。
返回：无。
异常：无。
副作用：无。

依据：specs/001-stockgroup-pipeline/contracts/coding-standard-compliance.md §三 D-01-EXT；
      规范 v1.1 R-01、R-03。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BadHolding:
    """反向样本：字段注释有意缺失或非中文。

    功能：反向样本的载体，只用于被检查器扫描。
    参数：见字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    code: str  # 标的代码，六位数字字符串
    qty: int
    cost_cents: int  # cost price in cents
    name: str = ""  # display name
