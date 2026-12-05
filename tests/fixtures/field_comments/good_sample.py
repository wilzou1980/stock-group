"""D-01-EXT 字段注释检查器的正向样本：每个 dataclass 字段都带中文注释。

功能：作为 `tools/check_field_comments.py` 的"应当判通过"输入，覆盖三种合法写法——
      行尾内联注释、字段上一行注释、以及带默认值的字段。
      本文件不是测试文件（文件名不以 test_ 开头），pytest 不会收集它。
参数：无。
返回：无。
异常：无。
副作用：无。

依据：specs/001-stockgroup-pipeline/contracts/coding-standard-compliance.md §三 D-01-EXT；
      规范 v1.1 R-01（不留未注释的变量）与 R-03（注释一律简体中文）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GoodHolding:
    """持仓样本：字段全部有中文注释。

    功能：正向样本的载体，只用于被检查器扫描。
    参数：见字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    code: str  # 标的代码，六位数字字符串
    qty: int  # 持仓数量（股），恒为正
    # 成本价，单位分，含买入费用
    cost_cents: int = 0

    @property
    def amount_cents(self) -> int:
        """持仓成本金额。

        功能：按数量乘单价算出成本金额，单位分。
        参数：无。
        返回：成本金额，单位分。
        异常：无。
        副作用：无。
        """
        return self.qty * self.cost_cents
